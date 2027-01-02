"""Do the pages people open still open, on this database? The release's own checks.

    manage.py release_checks

The server's updater runs it on the new version before anybody can reach it
(scripts/deploy/juristid-update.sh, docs/adr/0287), so the checks come with the release and
not from a person's computer. It reads the main pages as the head of the department and as
the lawyer with the most open Teemad, the newest open and the newest closed Teema
each of them may see included, through the whole application: the gate,
the templates and the real data.

Nothing is kept: every page is read inside a transaction that is rolled back, the session and
the audit row of the visit with it. It prints page names, statuses and error classes, never a
name, a title or an address of a record. Exit 1 when a page does not open.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.models import Count, Q
from django.test import Client
from django.urls import reverse

from app.accounts import shared_gate
from app.accounts.enums import AuthMode
from app.accounts.models import User, UserRole
from app.accounts.selectors import persona_candidates
from app.core.authorization import is_department_head
from app.matters.models import Matter

#: What people open every day, and what only the head of the department may open.
#: Each has to answer 200.
PAGES = (
    "matters:my_work",
    "matters:my_week_records",
    "matters:my_deadlines",
    "matters:department",
    "matters:matter_list",
    "search:search",
    "reporting:dashboard",
    "reporting:opinion_rows",
    "submissions:sent",
    "submissions:archive",
    "core:release_notes",
)
HEAD_PAGES = (
    "matters:department_changes",
    "register_watch:candidates",
    "register_watch:agendas",
    "register_watch:riigikogu",
    "register_watch:review",
)
BACKEND = "django.contrib.auth.backends.ModelBackend"


def readers() -> list[tuple[str, User]]:
    """The head, and the lawyer with the most open Teemad. Either may be missing."""
    people = persona_candidates()
    head = people.filter(role=UserRole.DEPARTMENT_HEAD).order_by("pk").first()
    lawyer = (
        people.filter(role=UserRole.SPECIALIST)
        .annotate(open_count=Count("owned_matters", filter=Q(owned_matters__closed_at=None)))
        .order_by("-open_count", "pk")
        .first()
    )
    return [(name, one) for name, one in (("head", head), ("lawyer", lawyer)) if one is not None]


def pages(person: User) -> Iterator[tuple[str, str]]:
    """The name, as it is printed, and the path of each page ``person`` may open."""
    head = is_department_head(person)
    for name in (*PAGES, *(HEAD_PAGES if head else ())):
        yield name, reverse(name)
    for label, is_open in (("open", True), ("closed", False)):
        found = (
            Matter.objects.visible_to(person)
            .filter(is_open=is_open)
            .order_by("-created_at")
            .first()
        )
        if found is not None:
            yield f"the newest {label} Teema", reverse("matters:matter_detail", args=[found.pk])


def look(person: User, path: str) -> str:
    """ "" when the page opens for ``person``; otherwise what happened instead."""
    host = next((one for one in settings.ALLOWED_HOSTS if one[:1] not in {"*", "."}), "localhost")
    client = Client(raise_request_exception=False, HTTP_HOST=host)
    with transaction.atomic():
        try:
            client.force_login(person, backend=BACKEND)
            session = client.session
            if shared_gate.is_shared_gate():
                visit: Any = SimpleNamespace(session=session, META={})
                shared_gate.open_gate(visit)
                client.cookies[settings.SESSION_COOKIE_NAME] = session.session_key or ""
            session.save()
            response = client.get(path, secure=True)
            if response.status_code == 200:
                return ""
            error = getattr(response, "exc_info", None)
            return f"{response.status_code}{f' {error[0].__name__}' if error else ''}"
        finally:
            transaction.set_rollback(True)


class Command(BaseCommand):
    help = "Open the main pages on this database, as the people who use them. Keeps nothing."

    def handle(self, *args: Any, **options: Any) -> None:
        if shared_gate.current_mode() not in {AuthMode.NONE, AuthMode.SHARED_GATE}:
            # A personal sign-in has its own second step, which nobody is here to take.
            self.stdout.write("release checks: no page was read, people sign in by themselves here")
            return
        people = readers()
        if not people:
            raise CommandError("there is nobody to read a page as")
        closed = []
        read = 0
        for who, person in people:
            for name, path in pages(person):
                answer = look(person, path)
                read += 1
                if answer:
                    closed.append(f"{name} as the {who}: {answer}")
        # A page that left the connection unusable would otherwise pass unnoticed.
        connection.ensure_connection()
        for line in closed:
            self.stdout.write(self.style.ERROR(f"does not open: {line}"))
        if closed:
            raise CommandError(f"{len(closed)} of {read} pages do not open")
        self.stdout.write(f"release checks: {read} pages open")
