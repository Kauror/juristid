"""Publishing to the live servers from the test server's page (docs/adr/0280)."""

from __future__ import annotations

import base64
import io
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from django.core.management import CommandError, call_command
from django.db import DatabaseError, transaction
from django.utils import timezone

from app.accounts import admin_session
from app.audit.enums import SecurityEventType
from app.audit.models import SecurityAuditEvent
from app.core.errors import DomainError
from app.version_update import publishing, reports
from app.version_update.models import Kind, Publication, PublishingOffer, Step
from tests.admin_session import apply_admin_gate, full_admin, verified
from tests.factories import UserFactory
from tests.test_version_update import FINGERPRINT, report

pytestmark = pytest.mark.django_db

PAGE = "/haldus/versioon/"
PUBLISH = "/haldus/versioon/avalda/"
WITHDRAW = "/haldus/versioon/vota-tagasi/"
WORDS = "kuus täiesti juhuslikku sõna ritta pandud"
NAMED = {"sequence": "7", "fingerprint": FINGERPRINT}

PRIVATE = rsa.generate_private_key(public_exponent=65537, key_size=3072)


def pem(key: Any) -> str:
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return str(public.decode())


SEALING_KEY = pem(PRIVATE)


def runs(**change: Any) -> dict[str, Any]:
    return {
        "sequence": 7,
        "fingerprint": FINGERPRINT,
        "version": "r201",
        "is_return": False,
        "changes": ["Otsing leiab ka lühendi järgi."],
        "sealing_key": SEALING_KEY,
        **change,
    }


def is_live(**change: Any) -> dict[str, Any]:
    return {
        "sequence": 7,
        "fingerprint": FINGERPRINT,
        "version": "r201",
        "published_at": "2026-12-24T09:32:00Z",
        **change,
    }


def say(offer: Any = None, published: Any = None) -> None:
    """What the host's script tells the app."""
    publishing.receive({"offer": offer, "published": published})


def ask(**change: Any) -> Publication | None:
    given = {
        "actor": UserFactory(),
        "sequence": 7,
        "fingerprint": FINGERPRINT,
        "urgent": False,
        "passphrase": WORDS,
        **change,
    }
    return publishing.publish(**given)


def command(*args: str) -> str:
    out = io.StringIO()
    call_command("version_update", *args, stdout=out)
    return out.getvalue().strip()


@pytest.fixture
def signed(client, settings):
    apply_admin_gate(settings)
    client.admin, client.secret = full_admin()
    reports.receive(report())
    say(runs())
    return verified(client, client.admin, client.secret)


def shown(client: Any) -> str:
    response = client.get(PAGE)
    assert response.status_code == 200
    return str(response.content.decode())


# -- the passphrase ------------------------------------------------------------------------


def test_the_host_opens_it_with_openssl_and_finds_the_request_number_in_it(tmp_path):
    """The host has no Python: this is the command it runs."""
    tool = shutil.which("openssl")
    if tool is None:
        pytest.skip("needs openssl")
    say(runs())
    item = ask()
    assert item is not None
    sealed = publishing.take(item.pk)
    assert sealed
    (tmp_path / "key").write_bytes(
        PRIVATE.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (tmp_path / "sealed").write_bytes(base64.b64decode(sealed))
    options = ["rsa_padding_mode:oaep", "rsa_oaep_md:sha256", "rsa_mgf1_md:sha256"]
    args = [tool, "pkeyutl", "-decrypt", "-inkey", "key", "-in", "sealed"]
    for option in options:
        args += ["-pkeyopt", option]
    done = subprocess.run(args, cwd=tmp_path, check=True, capture_output=True)  # noqa: S603
    assert done.stdout.decode() == f"{item.pk}\n{WORDS}"


def test_it_stands_nowhere_in_the_open_and_is_gone_when_taken(signed):
    signed.post(PUBLISH, {**NAMED, "passphrase": WORDS})
    item = Publication.objects.get()
    assert item.sealed and WORDS not in item.sealed
    event = SecurityAuditEvent.objects.get(event_type=SecurityEventType.VERSION_PUBLISHED)
    assert WORDS not in json.dumps(event.detail)

    sealed = command("publish-take", str(item.pk))
    assert sealed == item.sealed
    item.refresh_from_db()
    assert (item.state, item.sealed) == (Step.TAKEN, "")
    with pytest.raises(CommandError, match="not waiting"):
        command("publish-take", str(item.pk))


def test_one_nobody_takes_ends_and_the_passphrase_with_it(monkeypatch):
    say(runs())
    item = ask()
    assert item is not None
    monkeypatch.setattr("app.version_update.publishing.timezone.now", lambda: item.not_after)
    assert publishing.take(item.pk) is None
    assert command("publish-due") == "NOTHING"
    item.refresh_from_db()
    assert (item.state, item.reason, item.sealed) == (Step.FAILED, "LATE", "")


@pytest.mark.parametrize("bad", ["", "kaks\nrida", "õ" * 101, "x" * 201])
def test_one_that_cannot_be_a_passphrase_asks_nothing(bad):
    say(runs())
    assert ask(passphrase=bad) is None
    assert ask(passphrase="x" * 200) is not None


def test_an_error_report_does_not_name_it(signed, monkeypatch, settings):
    settings.DEBUG = False
    signed.raise_request_exception = False

    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("broken")

    monkeypatch.setattr("app.version_update.publishing._write", broken)
    seen: list[str] = []

    def keep(sender: Any, request: Any, **kwargs: Any) -> None:
        import sys

        from django.views.debug import ExceptionReporter

        seen.append(ExceptionReporter(request, *sys.exc_info()).get_traceback_text())

    from django.core.signals import got_request_exception

    got_request_exception.connect(keep)
    try:
        signed.post(PUBLISH, {**NAMED, "passphrase": WORDS})
    finally:
        got_request_exception.disconnect(keep)
    assert seen and "broken" in seen[0] and WORDS not in seen[0]


# -- what may be published --------------------------------------------------------------------


def test_only_the_release_the_host_named_and_only_once():
    assert ask() is None  # the host has said nothing
    say(runs())
    assert ask(sequence=6) is None and ask(fingerprint="b" * 64) is None
    assert ask() is not None
    assert ask() is None  # one is open
    say(published=is_live())
    assert ask() is None
    say()
    assert publishing.latest().offer is None and ask() is None


@pytest.mark.parametrize(
    "change",
    [
        {"sequence": 0},
        {"sequence": True},
        {"fingerprint": "x"},
        {"version": "<b>"},
        {"changes": "text"},
        {"is_return": 1},
        {"sealing_key": "none"},
        {"sealing_key": pem(rsa.generate_private_key(public_exponent=65537, key_size=2048))},
        {"sealing_key": pem(ec.generate_private_key(ec.SECP256R1()))},
        {"more": 1},
    ],
)
def test_a_word_of_the_host_that_cannot_be_read_changes_nothing(change):
    say(runs())
    with pytest.raises(DomainError, match="cannot be read"):
        say(runs(**change))
    assert publishing.latest().offer is not None


@pytest.mark.parametrize(
    "change", [{"published_at": "2026-12-24T09:32:00"}, {"published_at": None}, {"changes": []}]
)
def test_nor_does_one_about_what_is_published(change):
    say(published=is_live())
    with pytest.raises(DomainError, match="cannot be read"):
        say(published=is_live(**change))
    assert publishing.latest().published is not None


def test_what_the_host_said_a_day_ago_counts_no_more():
    say(runs())
    long_ago = timezone.now() - reports.SILENT_AFTER * 2
    PublishingOffer.objects.update(received_at=long_ago)
    assert publishing.latest().offer is None and ask() is None


# -- the host's commands ------------------------------------------------------------------------


def test_the_host_reads_five_words_and_says_what_came_of_it():
    say(runs())
    assert command("publish-due") == "NOTHING"
    item = ask(urgent=True)
    assert item is not None
    assert command("publish-due") == f"{item.pk} PUBLISH 7 {FINGERPRINT} true"
    with pytest.raises(CommandError, match="does not become"):
        command("publish-result", str(item.pk), "DONE")
    command("publish-take", str(item.pk))
    command("publish-result", str(item.pk), "FAILED", "--reason", "PASSPHRASE")
    command("publish-result", str(item.pk), "FAILED", "--reason", "PASSPHRASE")
    item.refresh_from_db()
    assert (item.state, item.get_reason_display()) == (Step.FAILED, "Vale parool")
    assert ask() is not None  # and it can be asked again


def test_the_host_says_what_may_be_published(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"offer": runs(), "published": None})))
    command("publishing")
    assert publishing.latest().offer is not None
    monkeypatch.setattr("sys.stdin", io.StringIO('{"offer": null, "published": null}'))
    command("publishing")
    assert publishing.latest().offer is None


@pytest.mark.parametrize(
    "change",
    [
        {"sequence": 8},
        {"fingerprint": "b" * 64},
        {"urgent": True},
        {"kind": Kind.WITHDRAW},
        {"sealed": "another"},
        {"state": Step.DONE},
    ],
)
def test_the_database_keeps_what_was_asked(change):
    say(runs())
    item = ask()
    assert item is not None
    with pytest.raises(DatabaseError), transaction.atomic():
        Publication.objects.filter(pk=item.pk).update(**change)
    with pytest.raises(DatabaseError), transaction.atomic():
        Publication.objects.filter(pk=item.pk).delete()


def test_the_trigger_names_the_steps_the_code_takes():
    path = Path(__file__).parents[1] / "app/version_update/migrations/0002_publishing.py"
    steps = set(re.findall(r"'([A-Z]+)>([A-Z]+)'", path.read_text(encoding="utf-8")))
    ends = {Step.DONE.value, Step.FAILED.value}
    assert steps == {("WAITING", "TAKEN"), ("WAITING", "FAILED")} | {("TAKEN", e) for e in ends}


# -- the page ----------------------------------------------------------------------------------


def test_a_server_that_publishes_nothing_says_nothing_about_it(signed):
    say()
    body = shown(signed)
    assert "Selle serveri versioon" not in body and "Avalda" not in body
    signed.post(PUBLISH, {**NAMED, "passphrase": WORDS})
    assert not Publication.objects.exists()


def test_it_is_published_and_taken_back(signed):
    body = shown(signed)
    assert "Avalda Koja serverile" in body and "Otsing leiab ka lühendi järgi." in body
    signed.post(PUBLISH, {**NAMED, "urgent": "on", "passphrase": WORDS})
    item = Publication.objects.get()
    assert item.urgent and item.requested_by == signed.admin
    body = shown(signed)
    assert "Ootab" in body and "Avalda Koja serverile" not in body

    publishing.take(item.pk)
    say(published=is_live())
    publishing.result(item.pk, Step.DONE)
    body = shown(signed)
    assert "Avaldatud" in body and "Avaldaja" in body and "Võta tagasi" in body
    assert "Avalda Koja serverile" not in body

    signed.post(WITHDRAW, NAMED)
    back = Publication.objects.get(kind=Kind.WITHDRAW)
    assert publishing.take(back.pk) == ""
    say(runs())
    publishing.result(back.pk, Step.DONE)
    assert "Avalda Koja serverile" in shown(signed)
    kinds = set(SecurityAuditEvent.objects.values_list("event_type", flat=True))
    assert {SecurityEventType.VERSION_PUBLISHED, SecurityEventType.VERSION_WITHDRAWN} <= kinds


def test_what_is_published_can_be_taken_back_when_nothing_may_be_published(signed):
    say(published=is_live())
    body = shown(signed)
    assert "Võta tagasi" in body and "Selle serveri versioon" not in body
    signed.post(PUBLISH, {**NAMED, "passphrase": WORDS})
    signed.post(WITHDRAW, {**NAMED, "fingerprint": "b" * 64})
    assert not Publication.objects.exists()
    signed.post(WITHDRAW, NAMED)
    assert Publication.objects.get().kind == Kind.WITHDRAW
    assert "Võta tagasi" not in shown(signed)


def test_an_older_published_version_is_taken_back_beside_the_one_that_runs(signed):
    say(runs(), is_live(sequence=5, fingerprint="b" * 64, version="r199"))
    body = shown(signed)
    assert "Avalda Koja serverile" in body and "Võta tagasi" in body and "r199" in body
    signed.post(WITHDRAW, {"sequence": "5", "fingerprint": "b" * 64})
    item = Publication.objects.get()
    assert (item.kind, item.version) == (Kind.WITHDRAW, "r199")
    body = shown(signed)  # one request at a time
    assert "Avalda Koja serverile" not in body and "Võta tagasi" not in body
    publishing.take(item.pk)
    publishing.result(item.pk, Step.FAILED, reason="NO_CONTACT")
    body = shown(signed)
    assert "GitHub ei vasta" in body and "Võta tagasi" in body and "Avalda Koja serverile" in body


def test_a_wrong_passphrase_is_named_and_can_be_typed_again(signed):
    signed.post(PUBLISH, {**NAMED, "urgent": "on", "passphrase": "vale"})
    item = Publication.objects.get()
    publishing.take(item.pk)
    publishing.result(item.pk, Step.FAILED, reason="PASSPHRASE")
    body = shown(signed)
    assert "Ebaõnnestus" in body and "Vale parool" in body
    assert 'name="urgent" checked' in body and 'name="passphrase"' in body


def test_a_host_that_does_not_come_is_named(signed, monkeypatch):
    signed.post(PUBLISH, {**NAMED, "passphrase": WORDS})
    Publication.objects.get()
    monkeypatch.setattr("app.version_update.publishing.LASTS", publishing.LASTS)
    item = Publication.objects.get()
    monkeypatch.setattr("app.haldus.version_update_views.timezone.now", lambda: item.not_after)
    assert "Server ei vasta" in shown(signed)


def test_the_passphrase_is_asked_for_only_after_the_fresh_proof(signed, monkeypatch):
    monkeypatch.setattr(admin_session, "needs_fresh_proof", lambda request: True)
    body = shown(signed)
    assert "Avalda Koja serverile" in body and 'name="passphrase"' not in body
    response = signed.post(PUBLISH, {**NAMED, "urgent": "on", "passphrase": WORDS})
    assert response.status_code == 302 and response.url != PAGE
    assert not Publication.objects.exists()
    assert WORDS not in json.dumps(dict(signed.session.items()), default=str)


def test_nobody_else_publishes_or_withdraws(client, settings):
    apply_admin_gate(settings)
    reports.receive(report())
    say(published=is_live())
    for address in (PUBLISH, WITHDRAW):
        client.post(address, {**NAMED, "passphrase": WORDS})
        assert client.get(address).status_code in (302, 404, 405)
    assert not Publication.objects.exists()
