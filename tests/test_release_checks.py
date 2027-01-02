"""`manage.py release_checks`: the release's own checks before it opens (docs/adr/0287)."""

from __future__ import annotations

from io import StringIO

import pytest
from django.contrib.sessions.models import Session
from django.core.management import CommandError, call_command
from django.urls import reverse

from app.accounts.enums import AuthMode
from app.accounts.models import UserRole
from app.audit.models import SecurityAuditEvent
from app.core.management.commands import release_checks
from app.matters.models import MatterQuerySet
from tests import factories
from tests.gate import apply_shared_gate

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def department(settings):
    apply_shared_gate(settings)
    head = factories.UserFactory(role=UserRole.DEPARTMENT_HEAD, display_name="Nimi Salajane")
    lawyer = factories.UserFactory(role=UserRole.SPECIALIST)
    factories.MatterFactory(owner=lawyer, title="Salajane pealkiri")
    factories.ArchiveMatterFactory(owner=lawyer, is_open=False)
    return head, lawyer


def _run() -> str:
    out = StringIO()
    try:
        call_command("release_checks", stdout=out, no_color=True)
    except CommandError as error:
        out.write(f"CommandError: {error}")
    return out.getvalue()


def test_every_page_opens_for_both_readers_and_nothing_is_kept():
    before = Session.objects.count(), SecurityAuditEvent.objects.count()
    count = 2 * (len(release_checks.PAGES) + 2) + len(release_checks.HEAD_PAGES)
    assert _run().strip() == f"release checks: {count} pages open"
    assert (Session.objects.count(), SecurityAuditEvent.objects.count()) == before


def test_each_reads_the_newest_teema_that_person_may_see(department, monkeypatch):
    """A Teema closed to the lawyer is no fault of the release."""
    seen = factories.MatterFactory(owner=department[1])
    hidden = factories.MatterFactory(owner=department[0])
    visible = MatterQuerySet.visible_to
    monkeypatch.setattr(
        MatterQuerySet,
        "visible_to",
        lambda self, user: visible(self, user).exclude(
            pk=hidden.pk if user == department[1] else None
        ),
    )
    paths = [dict(release_checks.pages(one))["the newest open Teema"] for one in department]
    assert paths == [reverse("matters:matter_detail", args=[one.pk]) for one in (hidden, seen)]


def test_a_page_that_fails_is_named_with_its_error_and_without_any_data(monkeypatch):
    def broken(*args, **kwargs):
        raise ValueError("Salajane pealkiri")

    monkeypatch.setattr("app.matters.department_views.render", broken)
    said = _run()
    assert "does not open: matters:department as the head: 500 ValueError" in said
    assert "pages do not open" in said
    assert "Salajane" not in said


def test_a_page_that_sends_people_to_the_gate_does_not_count_as_open(monkeypatch):
    monkeypatch.setattr(release_checks.shared_gate, "open_gate", lambda request: None)
    assert "matters:my_work as the lawyer: 302" in _run()


def test_without_anybody_to_read_as_it_fails(department):
    for person in department:
        person.is_active = False
        person.save()
    assert "nobody to read a page as" in _run()


def test_with_personal_sign_in_it_says_that_it_read_nothing(settings):
    settings.AUTH_MODE = AuthMode.LOCAL_PASSWORD
    assert "no page was read" in _run()
