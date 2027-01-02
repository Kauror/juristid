"""Load koda.ee articles with the Teemad they seem to be about (docs/adr/0283 §9).

The file is a list of ``{"url", "title", "published_on": "YYYY-MM-DD", "matters": [Teema id],
"reason"}``. An article already on a Teema or suggested before is skipped. The whole file is
checked first; one bad row loads nothing.
"""

from __future__ import annotations

import datetime as dt
import json
from argparse import ArgumentParser
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from app.ai_helpers import news_match
from app.core.errors import DomainError
from app.core.request_params import uuid_or_none
from app.matters.enums import WebsiteOverviewKind
from app.matters.models import Matter
from app.matters.publication_kind import classify_publication_url
from app.matters.website_overview_services import normalize_overview_news_url

LONGEST = {"title": 300, "reason": 500}


def _article(number: int, row: Any) -> news_match.Article:
    if not isinstance(row, dict):
        raise CommandError(f"Rida {number}: peab olema objekt.")
    title = str(row.get("title") or "").strip()
    reason = str(row.get("reason") or "").strip()
    wanted = {uuid_or_none(str(value)) for value in row.get("matters") or []}
    matters = list(
        Matter.objects.without_onenote_archive().filter(pk__in=wanted - {None}).order_by("pk")
    )
    try:
        url = normalize_overview_news_url(row.get("url"))
        day = dt.date.fromisoformat(str(row.get("published_on")))
    except (DomainError, ValueError) as error:
        raise CommandError(f"Rida {number}: {error}") from None
    if classify_publication_url(url) != WebsiteOverviewKind.NEWS:
        raise CommandError(f"Rida {number}: aadress ei ole koda.ee uudis.")
    if not wanted or len(matters) != len(wanted):
        raise CommandError(f"Rida {number}: teemat ei leitud.")
    for value, name in ((title, "title"), (reason, "reason")):
        if len(value) > (LONGEST[name]):
            raise CommandError(f"Rida {number}: {name} on liiga pikk.")
    if not title:
        raise CommandError(f"Rida {number}: pealkiri puudub.")
    return news_match.Article(url, title, day, matters, reason)


class Command(BaseCommand):
    help = "Laeb koda.ee uudiste ettepanekud lehele «Ootab otsust» (docs/adr/0283)."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("file", type=Path)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        listed = json.loads(options["file"].read_text("utf-8"))
        if not isinstance(listed, list):
            raise CommandError("Fail peab olema loend.")
        articles = [_article(number, row) for number, row in enumerate(listed, 1)]
        with transaction.atomic():
            done = news_match.load(articles)
            if options["dry_run"]:
                transaction.set_rollback(True)
        self.stdout.write(
            f"failis={len(articles)} lisatud={done.added} teemal_olemas={done.filed} "
            f"varem_pakutud={done.known} proov={options['dry_run']}"
        )
