"""Credit the 15 imported opinions whose sender was confirmed by hand (docs/adr/0259).

Lovable's register says each of these Teemad sent an opinion, and on which day,
but not who sent it; every figure therefore credited it to today's owner, who for
these 15 is not the lawyer who sent it. The senders below were confirmed in
Lovable (its `opinionResponsibilityExceptions`, 2026-12-09) and the owner decided
on 2026-12-14 to carry them into Juristid (option 1: four former colleagues by the
name their other Teemad already carry, plus Ireen).

Every line is checked before anything is written, and a line that would not hold
refuses the whole run: the Teema must be the one the Lovable topic is synchronised
to, with the reference shown here and a current imported «saadetud» statement on
exactly this day; an account name must be exactly one account; a former name must
already be some Teema's `Endine vastutaja`. A line already recorded the same way is
left alone, so the command can run twice. ``--dry-run`` runs everything and rolls
it back.
"""

from __future__ import annotations

import datetime
from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

BASIS = (
    "Saatja kinnitatud Lovable'is (opinionResponsibilityExceptions, 9.12.2026); "
    "omaniku otsus 14.12.2026."
)

#: Lovable topic id, reference, sent day, who sent it.
CONFIRMED: tuple[tuple[str, str, str, str], ...] = (
    ("819e5dc3-64f4-4944-917b-59d40fecb9af", "2021_11", "2021-02-02", "Mari-Lii"),
    ("4740efa5-8742-495e-9cf9-35c02aa4679f", "2022_5", "2022-01-20", "Kaspar"),
    ("34684660-5d52-43fb-a962-d2755e8e2d40", "2022_68", "2022-07-18", "Kaspar"),
    ("4f856c53-2696-498c-9afd-9e7b48f52f83", "2022_74", "2022-06-06", "Ann"),
    ("bb70015b-bea4-4d5e-a53e-3c03304c646d", "2022_113", "2022-07-18", "Kaspar"),
    ("ecf24820-18ec-47c3-a089-627bf171bfec", "2023_1", "2023-01-12", "Kaspar"),
    ("9bae7e70-4ee4-4b9d-87c4-c916cd0836d6", "2023_39", "2023-03-10", "Kaspar"),
    ("11da56eb-13d4-4d18-ad86-ddd41999becd", "2023_47", "2023-05-31", "Kaspar"),
    ("f4c88f60-7d33-4e05-b51f-8c708d531060", "2023_86", "2023-07-06", "Kaspar"),
    ("1f5126c1-e44a-41ac-aa05-6ac9173b19eb", "2023_163", "2023-11-16", "Martin"),
    ("3c42a0fa-ee5a-4f31-8c5d-43e3750abf3d", "2023_164", "2023-11-20", "Martin"),
    ("8dd67156-7ca4-4c07-8d69-13965ee7e455", "2023_192", "2023-12-15", "Martin"),
    ("26173b94-dd1e-4781-8c95-0bd3410f852a", "2024_93", "2024-06-27", "Ann"),
    ("21f9a776-d2af-4797-a102-b87cb8a2ce03", "2024_104", "2024-07-12", "Ann"),
    ("dc3b2168-766e-4898-a295-5ab48981e895", "2026_209", "2026-09-30", "Ireen"),
)


class _DryRun(Exception):
    pass


def _person(name: str) -> tuple[Any, str]:
    """``(account, "")`` or ``(None, former name)`` for ``name``, or `CommandError`."""
    from app.matters.models import Matter

    wanted = " ".join(name.split()).casefold()
    accounts = [
        user
        for user in get_user_model().objects.all()
        if " ".join((user.display_name or "").split()).casefold() == wanted
    ]
    if len(accounts) > 1:
        raise CommandError(f"«{name}» on mitu kasutajat.")
    if accounts:
        return accounts[0], ""
    formers = {
        " ".join(value.split())
        for value in Matter.all_objects.exclude(former_owner_name="").values_list(
            "former_owner_name", flat=True
        )
        if " ".join(value.split()).casefold() == wanted
    }
    if len(formers) != 1:
        raise CommandError(f"«{name}» pole ühegi teema endine vastutaja ega kasutaja.")
    return None, formers.pop()


class Command(BaseCommand):
    help = "Credit 15 imported opinions to their confirmed senders (docs/adr/0259)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--dry-run", action="store_true", help="Run and roll back.")

    def handle(self, *args: Any, **options: Any) -> None:
        from app.legacy_import.lovable_sync_models import (
            ImportedOpinionCredit,
            OpinionOutcome,
            current_opinion_outcomes,
        )
        from app.matters.models import Matter

        planned: list[dict[str, Any]] = []
        for source_id, reference, day, name in CONFIRMED:
            sent_on = datetime.date.fromisoformat(day)
            matter_ids = set(
                Matter.all_objects.filter(
                    lovable_opinion_outcomes__source_id=source_id
                ).values_list("pk", flat=True)
            )
            if len(matter_ids) != 1:
                raise CommandError(f"{reference}: Lovable'i teemale ei vasta üks teema.")
            matter = Matter.all_objects.select_related("owner").get(pk=matter_ids.pop())
            if matter.display_reference != reference:
                raise CommandError(f"{reference}: teema viide on {matter.display_reference}.")
            outcome = current_opinion_outcomes([matter.pk]).get(matter.pk)
            if outcome is None or outcome.outcome != OpinionOutcome.SENT:
                raise CommandError(f"{reference}: imporditud «saadetud» seisu pole.")
            if outcome.sent_on != sent_on:
                raise CommandError(f"{reference}: saatmise päev on {outcome.sent_on}, mitte {day}.")
            owner, former = _person(name)
            planned.append(
                {
                    "reference": reference,
                    "matter": matter,
                    "sent_on": sent_on,
                    "owner": owner,
                    "former": former,
                    "was": (
                        matter.owner.display_name
                        if matter.owner is not None
                        else matter.former_owner_name or "—"
                    ),
                }
            )

        written = kept = 0
        try:
            with transaction.atomic():
                for row in planned:
                    existing = ImportedOpinionCredit.objects.filter(
                        matter=row["matter"], sent_on=row["sent_on"]
                    ).first()
                    same = existing is not None and (
                        existing.owner_id == (row["owner"].pk if row["owner"] else None)
                        and existing.former_owner_name == row["former"]
                    )
                    if existing is not None and not same:
                        raise CommandError(f"{row['reference']}: saatja on juba teisiti kirjas.")
                    if existing is None:
                        ImportedOpinionCredit.objects.create(
                            matter=row["matter"],
                            sent_on=row["sent_on"],
                            owner=row["owner"],
                            former_owner_name=row["former"],
                            basis=BASIS,
                        )
                        written += 1
                    else:
                        kept += 1
                    who = row["owner"].display_name if row["owner"] else f"{row['former']} (endine)"
                    self.stdout.write(
                        f"{row['reference']}\t{row['sent_on']}\t{row['was']} → {who}"
                        f"\t{'uus' if existing is None else 'juba kirjas'}"
                    )
                if options["dry_run"]:
                    raise _DryRun
        except _DryRun:
            self.stdout.write(
                f"DRY-RUN: {written} would be written, {kept} already there; rolled back."
            )
            return
        self.stdout.write(f"APPLIED: {written} written, {kept} already there.")
