"""Decide a reviewed list of held OneNote items as one act (owner decision 11.12).

Each line of ``--list`` is ``KEY;DECISION;TEEMA;REASON``:

* ``shared:…;ASSOCIATE;2026_42;reason`` puts a shared page's file on that one
  of its Teemad, exactly as the Haldus page does. ``ALL`` in place of the Teema
  puts it on every Teema the page is linked to (owner decision 14.12).
* ``import:…;REJECT;;reason`` rejects a held copy. It is refused unless the
  same bytes are already on a live document in Juristid, or will be after an
  ASSOCIATE earlier in the same list. A copy is never the only one dropped.

Every line is checked before anything is written: an item that is gone,
already decided, not offering the decision, or whose Teema is not one of its
candidates stops the whole list. Each decision then goes through
``onenote_coverage.decide_hold`` with the item's current token, one
transaction per item, and the run stops at the first refusal. ``--dry-run``
checks only and writes nothing (the file bytes are checked for presence, not
stored).

The files are real Koda material: writing needs ``REAL_DATA_ALLOWED``.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db.models import Q

from app.core.errors import DomainError
from app.legacy_import import onenote_coverage as cov
from app.legacy_import.onenote_coverage_models import HoldDecisionKind, HoldScope

DECISIONS = (HoldDecisionKind.ASSOCIATE, HoldDecisionKind.REJECT)
#: In the Teema field of an ASSOCIATE line: every Teema the shared page is linked to.
ALL = "ALL"


def read_list(path: str) -> list[tuple[str, str, str, str]]:
    rows: list[tuple[str, str, str, str]] = []
    with open(path, encoding="utf-8-sig") as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(";", 3)
            if len(parts) != 4:
                raise CommandError(f"Rida pole kujul VÕTI;OTSUS;TEEMA;PÕHJUS: {line[:120]!r}")
            key, decision, teema, reason = (p.strip() for p in parts)
            if decision not in DECISIONS:
                raise CommandError(f"Tundmatu otsus {decision!r} ({key}).")
            if (decision == HoldDecisionKind.ASSOCIATE) != bool(teema):
                raise CommandError(f"Teema käib ainult ASSOCIATE juurde ({key}).")
            rows.append((key, decision, teema, reason))
    keys = [r[0] for r in rows]
    if len(keys) != len(set(keys)):
        raise CommandError("Nimekirjas on sama kirje mitu korda.")
    return rows


def _user(given: str, what: str) -> Any:
    from django.contrib.auth import get_user_model

    user = get_user_model().objects.filter(Q(upn__iexact=given) | Q(email__iexact=given)).first()
    if user is None:
        raise CommandError(f"{what}: kasutajat {given!r} ei ole.")
    return user


def _reference(teema: cov.HoldTeema) -> str:
    return teema.reference.replace("-", "_")


def _bytes_on_a_document(sha256: str) -> bool:
    from app.documents.models import DocumentVersion

    return DocumentVersion.objects.filter(
        sha256=sha256,
        document__removed_at__isnull=True,
        document__matter__deleted_at__isnull=True,
    ).exists()


def plan(rows: list[tuple[str, str, str, str]], *, viewer: Any) -> list[dict[str, Any]]:
    """Check every line against the items as they are now; raise on the first misfit."""
    items, _hidden, _counts = cov.held_items(viewer=viewer)
    by_key = {i.key: i for i in items}
    associated: set[str] = set()
    out: list[dict[str, Any]] = []
    problems: list[str] = []
    for key, decision, reference, reason in rows:
        item = by_key.get(key)
        if item is None:
            problems.append(f"{key}: ei ole ootel (otsustatud, kadunud või pole nähtav)")
            continue
        if len(reason) < 10:
            problems.append(f"{key}: põhjus on liiga lühike")
            continue
        if decision not in item.options:
            problems.append(f"{key}: otsust {decision} ei pakuta")
            continue
        link_id = ""
        every = reference == ALL
        if decision == HoldDecisionKind.ASSOCIATE:
            if item.scope != HoldScope.SHARED_FILE:
                problems.append(f"{key}: ASSOCIATE ainult jagatud lehe failile")
                continue
            if not every:
                found = [t for t in item.teemad if _reference(t) == reference]
                if len(found) != 1:
                    problems.append(f"{key}: teema {reference} pole selle faili valikus")
                    continue
                link_id = found[0].link_id
            _content, note = cov._sealed_bytes(item, read=False)
            if note:
                problems.append(f"{key}: algse faili baite ei ole ({note})")
                continue
            associated.add(item.resource.sha256)
        else:
            if item.scope == HoldScope.SHARED_FILE:
                problems.append(f"{key}: jagatud faili selle nimekirjaga tagasi ei lükata")
                continue
            sha = item.resource.sha256 if item.revision is None else item.revision.sha256
            if sha not in associated and not _bytes_on_a_document(sha):
                problems.append(f"{key}: samu baite pole Juristis ega selles nimekirjas varem")
                continue
        out.append(
            {
                "key": key,
                "decision": decision,
                "link_id": link_id,
                "all": every,
                "teemad": len(item.teemad) if every else 1,
                "reason": reason,
            }
        )
    if problems:
        shown = "\n".join(problems[:40])
        more = f"\n… ja veel {len(problems) - 40}" if len(problems) > 40 else ""
        raise CommandError(
            f"Nimekiri ei sobi ({len(problems)} rida), midagi ei kirjutatud:\n{shown}{more}"
        )
    return out


class Command(BaseCommand):
    help = "OneNote'i ootel kirjete ülevaadatud nimekiri: ASSOCIATE / REJECT."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--list", required=True)
        parser.add_argument("--actor", required=True, help="Otsustaja (haldur).")
        parser.add_argument("--viewer", required=True, help="Isik, kes näeb kõiki teemasid.")
        parser.add_argument("--expect", type=int, default=None, help="Ridade arv nimekirjas.")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        rows = read_list(options["list"])
        if options["expect"] is not None and options["expect"] != len(rows):
            raise CommandError(f"Nimekirjas on {len(rows)} rida, oodati {options['expect']}.")
        actor = _user(options["actor"], "--actor")
        viewer = _user(options["viewer"], "--viewer")
        planned = plan(rows, viewer=viewer)
        tally = Counter(p["decision"] for p in planned)
        on_teemad = sum(p["teemad"] for p in planned if p["decision"] == HoldDecisionKind.ASSOCIATE)
        if options["dry_run"]:
            self.stdout.write(
                f"PROOVIJOOKS, midagi ei salvestatud: {len(planned)} rida sobib "
                f"({dict(sorted(tally.items()))}); teemadele: {on_teemad}"
            )
            return
        if not getattr(settings, "REAL_DATA_ALLOWED", False):
            raise CommandError("Kirjutamine vajab REAL_DATA_ALLOWED.")
        done: Counter[str] = Counter()
        for n, p in enumerate(planned, 1):
            try:
                item = cov.held_item(p["key"], viewer=viewer)
                if p["decision"] == HoldDecisionKind.REJECT:
                    sha = item.resource.sha256 if item.revision is None else item.revision.sha256
                    if not _bytes_on_a_document(sha):
                        raise CommandError(
                            f"Peatus real {n} ({p['key']}): koopia baite pole Juristis. "
                            f"Enne seda tehtud: {dict(sorted(done.items()))}"
                        )
                cov.decide_hold(
                    p["key"],
                    actor=actor,
                    viewer=viewer,
                    decision=p["decision"],
                    reason=p["reason"],
                    token=cov.item_token(item),
                    link_id=p["link_id"],
                    all_teemad=p["all"],
                    client={"user_agent": "manage.py onenote_hold_list"},
                )
            except (DomainError, cov.HoldNotFound) as error:
                code = getattr(error, "code", type(error).__name__)
                raise CommandError(
                    f"Peatus real {n} ({p['key']}): {code} {error}. "
                    f"Enne seda tehtud: {dict(sorted(done.items()))}"
                ) from error
            done[p["decision"]] += 1
            if p["decision"] == HoldDecisionKind.ASSOCIATE:
                done["teemadele"] += p["teemad"]
            if n % 200 == 0:
                self.stdout.write(f"{n}/{len(planned)}")
        self.stdout.write(f"Tehtud: {dict(sorted(done.items()))}")
