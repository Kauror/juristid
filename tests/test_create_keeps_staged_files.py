"""«Uus teema» never files a Teema without a file the form still shows (FUNA-01).

The defect: a lawyer chose a file, left the form open overnight and pressed
«Salvesta». The staging had passed its 12-hour grace (`PENDING_UPLOAD_GRACE_HOURS`),
`get_session` read it as absent, and the Teema was filed **without the file**
under an unqualified «Teema „…” on loodud.». The lawyer believed the ministry's
letter was on the Teema; it was not.

The rule now: a save whose form names a staged file it can no longer file — the
staging expired, the `intake-sweeper` deleted it, a held file's bytes are gone —
is refused before anything is written, naming each file, with everything typed
kept and a fresh token to stage the files again. Everything else is unchanged:
the happy path, a refused save keeping its files, an interrupted save losing
nothing, and the one-time form token.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from app.core.errors import DomainError
from app.documents import pending
from app.documents.models import Document
from app.matters import intake_staging
from app.matters.intake import create_from_form
from app.matters.models import Matter, MatterReferenceSequence
from app.matters.staging import MatterIntakeFile, MatterIntakeSession
from app.matters.view_support import CREATE_FORM_ALREADY_SUBMITTED
from tests import synthetic_corpus as corpus

pytestmark = pytest.mark.django_db

CREATE = reverse("matters:matter_create")
STAGE = reverse("matters:intake_stage")
INTAKE = reverse("matters:intake")


def _client(user: Any, *, raise_errors: bool = True) -> Client:
    client = Client(raise_request_exception=raise_errors)
    client.force_login(user)
    return client


def _token(client: Client) -> str:
    html = client.get(CREATE).content.decode()
    match = re.search(r'name="intake" value="([^"]+)"', html)
    assert match, "the create form rendered no token"
    return match.group(1)


def _pdf(name: str, text: str = "Ministeeriumi kiri") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, corpus.text_pdf([text]), "application/pdf")


def _stage(client: Client, token: str, *names: str) -> list[MatterIntakeFile]:
    response = client.post(STAGE, {"intake": token, "files": [_pdf(name) for name in names]})
    assert response.status_code == 200, response.content.decode()[:500]
    return list(MatterIntakeFile.objects.filter(session_id=token).order_by("ordinal"))


def _form(title: str, owner: Any, token: str, staged: list[MatterIntakeFile], **extra: Any):
    """What the browser posts: the fields, the token, and one title per staged row."""
    return {
        "title": title,
        "owner": str(owner.pk),
        "intake": token,
        **{f"intake_title__{row.pk}": row.original_filename for row in staged},
        **extra,
    }


def _hours_later(token: str, hours: float) -> None:
    """The form was opened `hours` ago: move its expiry as the clock would have."""
    MatterIntakeSession.objects.filter(pk=token).update(
        expires_at=timezone.now() + timedelta(hours=12) - timedelta(hours=hours)
    )


def _documents(title: str) -> list[str]:
    matter = Matter.objects.get(title=title)
    return sorted(Document.objects.filter(matter=matter).values_list("title", flat=True))


def _numbers() -> dict[int, int]:
    return dict(MatterReferenceSequence.objects.values_list("year", "last_number"))


def _refusal(response: Any) -> str:
    return " ".join(response.context["form"].non_field_errors())


# ---------------------------------------------------------------------------
# The defect and its controls
# ---------------------------------------------------------------------------


def test_within_the_grace_the_staged_file_is_filed(specialist):
    """The happy path, unchanged: one hour later the file is on the Teema."""
    client = _client(specialist)
    token = _token(client)
    staged = _stage(client, token, "kaaskiri.pdf")
    _hours_later(token, 1)

    response = client.post(CREATE, _form("Tunni pärast", specialist, token, staged), follow=True)

    assert response.redirect_chain
    assert _documents("Tunni pärast") == ["kaaskiri.pdf"]
    assert "on loodud koos 1 failiga" in response.content.decode()


def test_past_the_grace_the_save_is_refused_naming_the_file(specialist):
    """FUNA-01 itself: thirteen hours later nothing is filed, and the file is named."""
    client = _client(specialist)
    token = _token(client)
    staged = _stage(client, token, "kaaskiri.pdf", "eelnou.pdf")
    _hours_later(token, 13)
    numbers = _numbers()

    response = client.post(
        CREATE,
        _form("Üle öö", specialist, token, staged, notes="Minu märkus jääb alles"),
    )

    assert response.status_code == 400
    assert not Matter.objects.filter(title="Üle öö").exists()
    assert _numbers() == numbers
    message = _refusal(response)
    assert message == (
        "Teemat ei loodud: failid „kaaskiri.pdf”, „eelnou.pdf” on aegunud — pooleli "
        "vormile lisatud faile hoitakse 12 tundi. Lisa failid uuesti ja vajuta «Salvesta»."
    )
    html = response.content.decode()
    # Above the form, announced, like every other refused save.
    assert re.search(r'<p class="formerror" role="alert">Teemat ei loodud: failid', html)
    # Everything typed is still there.
    assert 'value="Üle öö"' in html
    assert "Minu märkus jääb alles" in html
    # And the expired rows are not offered again: the form gets a fresh token
    # the files can be staged into, so the next save files them.
    fresh = response.context["intake_session"]
    assert str(fresh.pk) != token
    assert fresh.is_usable
    assert not response.context["intake_files"]


def test_after_the_refusal_staging_again_and_saving_files_the_file(specialist):
    client = _client(specialist)
    token = _token(client)
    staged = _stage(client, token, "kaaskiri.pdf")
    _hours_later(token, 13)
    refused = client.post(CREATE, _form("Uuesti lisatud", specialist, token, staged))
    fresh = str(refused.context["intake_session"].pk)

    restaged = _stage(client, fresh, "kaaskiri.pdf")
    client.post(CREATE, _form("Uuesti lisatud", specialist, fresh, restaged))

    assert _documents("Uuesti lisatud") == ["kaaskiri.pdf"]


def test_a_renamed_staged_file_is_named_by_the_title_the_form_showed(specialist):
    client = _client(specialist)
    token = _token(client)
    [row] = _stage(client, token, "skann_0412.pdf")
    _hours_later(token, 13)
    data = _form("Ümbernimetatud", specialist, token, [])
    data[f"intake_title__{row.pk}"] = "Ministeeriumi kiri"

    response = client.post(CREATE, data)

    assert response.status_code == 400
    assert "fail „Ministeeriumi kiri” on aegunud" in _refusal(response)
    assert "Lisa fail uuesti" in _refusal(response)


@pytest.mark.parametrize("via_command", [False, True])
def test_staging_the_sweeper_deleted_is_refused_naming_the_file(specialist, via_command):
    """Swept means gone: no session, no row, no bytes — the form still names it."""
    client = _client(specialist)
    token = _token(client)
    staged = _stage(client, token, "kaaskiri.pdf")
    _hours_later(token, 13)
    if via_command:
        call_command("prune_intake_staging")
    else:
        intake_staging.sweep_stale_sessions()
    assert not MatterIntakeSession.objects.filter(pk=token).exists()
    assert not MatterIntakeFile.objects.filter(pk=staged[0].pk).exists()

    response = client.post(CREATE, _form("Pühitud", specialist, token, staged))

    assert response.status_code == 400
    assert not Matter.objects.filter(title="Pühitud").exists()
    assert "fail „kaaskiri.pdf” on aegunud" in _refusal(response)


def test_a_file_the_person_took_off_the_form_is_not_a_lost_file(specialist):
    """× pressed while the save was on its way: the row is removed, not lost."""
    client = _client(specialist)
    token = _token(client)
    kept, removed = _stage(client, token, "jaab.pdf", "eemaldatud.pdf")
    intake_staging.remove_file(
        session=MatterIntakeSession.objects.get(pk=token), file_id=removed.pk
    )

    client.post(CREATE, _form("Üks eemaldatud", specialist, token, [kept, removed]))

    assert _documents("Üks eemaldatud") == ["jaab.pdf"]


def test_a_form_naming_no_staged_row_is_not_refused(specialist):
    """Only the rows the form showed count. A form with none files as before —
    the expired session itself is not a reason to refuse (docs/adr/0064)."""
    client = _client(specialist)
    token = _token(client)
    _stage(client, token, "kaaskiri.pdf")
    _hours_later(token, 13)

    client.post(CREATE, _form("Ridadeta", specialist, token, []))

    assert _documents("Ridadeta") == []


# ---------------------------------------------------------------------------
# Refusals and interruptions lose nothing
# ---------------------------------------------------------------------------


def test_a_validation_refusal_keeps_the_staged_file_and_the_typed_data(specialist):
    client = _client(specialist)
    token = _token(client)
    staged = _stage(client, token, "kaaskiri.pdf")

    refused = client.post(
        CREATE,
        _form("", specialist, token, staged, notes="Kirjutatud märkus"),
    )

    assert refused.status_code == 400
    assert [row["filename"] for row in refused.context["intake_files"]] == ["kaaskiri.pdf"]
    assert str(refused.context["intake_session"].pk) == token
    assert "Kirjutatud märkus" in refused.content.decode()

    client.post(CREATE, _form("Parandatud", specialist, token, staged))
    assert _documents("Parandatud") == ["kaaskiri.pdf"]


def test_a_validation_refusal_past_the_grace_says_both(specialist):
    client = _client(specialist)
    token = _token(client)
    staged = _stage(client, token, "kaaskiri.pdf")
    _hours_later(token, 13)

    refused = client.post(CREATE, _form("", specialist, token, staged))

    assert refused.status_code == 400
    assert refused.context["form"].errors.get("title")
    assert "fail „kaaskiri.pdf” on aegunud" in _refusal(refused)


def test_an_interrupted_save_loses_no_staged_file_and_the_retry_files_it(specialist, monkeypatch):
    """The token was claimed and the file promoted, then the save failed.

    Everything rolls back together — the claim, the Teema, its Document — and
    the staged bytes are released only after a commit, so the same form saves
    the file on the retry.
    """
    client = _client(specialist, raise_errors=False)
    token = _token(client)
    staged = _stage(client, token, "kaaskiri.pdf")
    numbers = _numbers()

    def broken(**_kwargs: Any) -> None:
        raise RuntimeError("the database went away after the files were filed")

    monkeypatch.setattr("app.matters.intake.link_ticked_similar_matters", broken)
    failed = client.post(CREATE, _form("Katkestatud", specialist, token, staged))
    assert failed.status_code == 500
    assert not Matter.objects.filter(title="Katkestatud").exists()
    assert _numbers() == numbers
    session = MatterIntakeSession.objects.get(pk=token)
    assert session.consumed_at is None
    assert intake_staging.staging_storage().exists(staged[0].storage_key)

    monkeypatch.undo()
    client.post(CREATE, _form("Katkestatud", specialist, token, staged))
    assert _documents("Katkestatud") == ["kaaskiri.pdf"]


def test_a_refused_save_after_the_claim_keeps_the_staged_file(specialist, monkeypatch):
    client = _client(specialist)
    token = _token(client)
    staged = _stage(client, token, "kaaskiri.pdf")

    def refusing(**_kwargs: Any) -> None:
        raise DomainError("Valitud sarnast teemat ei leitud.")

    monkeypatch.setattr("app.matters.intake.link_ticked_similar_matters", refusing)
    refused = client.post(CREATE, _form("Keelatud", specialist, token, staged))
    assert refused.status_code == 400
    assert [row["filename"] for row in refused.context["intake_files"]] == ["kaaskiri.pdf"]

    monkeypatch.undo()
    client.post(CREATE, _form("Keelatud", specialist, token, staged))
    assert _documents("Keelatud") == ["kaaskiri.pdf"]


# ---------------------------------------------------------------------------
# The one-time token still holds
# ---------------------------------------------------------------------------


def test_a_saved_form_posted_again_is_answered_with_its_teema(specialist):
    """A replay names the staged rows of a session it consumed: not lost files."""
    client = _client(specialist)
    token = _token(client)
    staged = _stage(client, token, "kaaskiri.pdf")
    data = _form("Kord salvestatud", specialist, token, staged)
    first = client.post(CREATE, data)
    assert first.status_code == 302
    # A day later, after the sweeper released the files.
    MatterIntakeSession.objects.filter(pk=token).update(
        expires_at=timezone.now() - timedelta(hours=12)
    )
    intake_staging.sweep_stale_sessions()

    again = client.post(CREATE, data, follow=True)

    assert again.redirect_chain[-1][0] == first["Location"]
    assert CREATE_FORM_ALREADY_SUBMITTED in again.content.decode()
    assert Matter.objects.filter(title="Kord salvestatud").count() == 1
    assert _documents("Kord salvestatud") == ["kaaskiri.pdf"]


def test_the_service_refuses_a_lost_file_on_a_direct_call(specialist):
    """The rule lives in `create_from_form`, so a door that skips the view's
    check — or a sweep that lands between the view's read and the claim —
    is refused too, and the claim rolls back with it."""
    client = _client(specialist)
    token = _token(client)
    [row] = _stage(client, token, "kaaskiri.pdf")
    _hours_later(token, 13)
    numbers = _numbers()

    with pytest.raises(DomainError, match=r"fail „kaaskiri\.pdf” on aegunud"):
        create_from_form(
            actor=specialist,
            data={"title": "Otse", "owner": specialist},
            data_class="",
            form_token=token,
            earlier_tokens=[],
            confirmed=False,
            # What the view resolves for an expired session.
            intake_session=None,
            staged_titles={str(row.pk): "kaaskiri.pdf"},
            resumed=[],
            chosen=[],
            link_targets=[],
        )

    assert not Matter.objects.filter(title="Otse").exists()
    assert _numbers() == numbers
    assert MatterIntakeSession.objects.get(pk=token).consumed_at is None


# ---------------------------------------------------------------------------
# Staging into a form whose staging expired, and held files
# ---------------------------------------------------------------------------


def test_choosing_a_file_on_an_expired_form_names_the_expired_ones(specialist):
    """The answer replaces the file list with a fresh session's, so the expired
    rows would leave the page without a word; the panel names them instead."""
    client = _client(specialist)
    token = _token(client)
    _stage(client, token, "vana.pdf")
    _hours_later(token, 13)

    response = client.post(STAGE, {"intake": token, "files": [_pdf("uus.pdf")]})

    assert response.status_code == 200
    assert str(response.context["intake_session"].pk) != token
    assert [row["filename"] for row in response.context["intake_files"]] == ["uus.pdf"]
    assert response.context["intake_errors"] == (
        "Fail „vana.pdf” on aegunud — pooleli vormile lisatud faile hoitakse 12 tundi. "
        "Lisa fail uuesti.",
    )
    assert 'role="alert"' in response.content.decode()


def _held(client: Client, specialist: Any, title: str) -> list[str]:
    refused = client.post(
        CREATE,
        {
            "title": title,
            "owner": str(specialist.pk),
            "policy_area_other_selected": "on",
            "files": _pdf("hoitud.pdf"),
        },
    )
    assert refused.status_code == 400
    return [item.key for item in refused.context["held_files"]]


def test_a_held_file_whose_bytes_are_gone_refuses_the_save(specialist):
    client = _client(specialist)
    keys = _held(client, specialist, "Hoitud")
    pending.pending_storage().delete(keys[0])

    response = client.post(
        CREATE, {"title": "Hoitud", "owner": str(specialist.pk), "pending": keys}
    )

    assert response.status_code == 400
    assert not Matter.objects.filter(title="Hoitud").exists()
    assert "fail „hoitud.pdf” on aegunud" in _refusal(response)
    # Not offered again, so the corrected save is not refused a second time.
    assert not response.context["held_files"]


def test_a_held_file_this_session_forgot_is_counted(specialist):
    client = _client(specialist)
    keys = _held(client, specialist, "Unustatud")
    session = client.session
    session[pending.SESSION_KEY] = {}
    session.save()

    response = client.post(
        CREATE, {"title": "Unustatud", "owner": str(specialist.pk), "pending": keys}
    )

    assert response.status_code == 400
    assert _refusal(response).startswith("Teemat ei loodud: varem lisatud fail on aegunud")


def test_saabunud_refuses_a_lost_held_file_too(specialist):
    client = _client(specialist)
    keys = _held(client, specialist, "Saabunud hoitud")
    pending.pending_storage().delete(keys[0])

    response = client.post(
        INTAKE,
        {
            "title": "Saabunud hoitud",
            "owner": str(specialist.pk),
            "pending": keys,
            "uploads": _pdf("uus.pdf"),
        },
    )

    assert response.status_code == 400
    assert not Matter.objects.filter(title="Saabunud hoitud").exists()
    assert "fail „hoitud.pdf” on aegunud" in response.content.decode()
