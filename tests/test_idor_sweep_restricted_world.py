"""Every route that takes an id, fed real hidden ids, as everybody who must learn nothing.

The resolver-wide sweep in `tests/qa_audit/test_qa_authz_routes.py` fills a
child id it has no object for with a random UUID, and its world holds nothing
RESTRICTED, so for the routes that act on a child record it could not fail
(audit 2026-10-17, JTEST-009). This sweep is built the other way round, after
the audit's own probe (`test_b10_idor_sweep.py`):

* **The routes come from the resolver**, not from a hand list. Every pattern
  with a converter is either filled from the world (`_candidates`) or named in
  `NOT_MATTER_DATA` with the reason; `test_every_id_route_is_swept_or_named`
  fails on a new route that is neither.
* **The ids are real, and hidden.** The world is the one
  `tests/test_read_side_existence_oracles.py` builds — a RESTRICTED Matter with
  every kind of child, and every kind of child RESTRICTED under a visible
  Matter — plus what those children do not cover: an opinion follow-up and its
  check, a suggested plan step, an assignment notice, a thumbnail and a
  commencement reminder (docs/adr/0188). Every
  route gets the object of the kind it acts on; `remove_record` and
  `update_field` are swept once per kind and once per field.
* **The ids are proved real** (`test_the_sweep_ids_reach_their_records`): the
  owner, who may see all of it, gets no 404 on any of the requests. Without
  that half an id of the wrong kind would 404 for everybody and the sweep would
  pass for the wrong reason.

Each route is then called with GET and an empty POST as an ADMINISTRATOR and
the shared-gate visitor with no persona. (A READER — collaborating or not — was
swept as an outsider until docs/adr/0181 made it an authorized internal user;
`test_a_reader_reads_every_hidden_record_the_owner_reads` now holds that it
reads what the owner reads.) A request fails the sweep when:

* the response carries any hidden token, or a file route answers 200;
* it is a 5xx;
* a POST changed any row (`_fingerprint`);
* for a hidden id, the answer is not a refusal that says nothing about the
  record — 404, 405, or the gate visitor's redirect to the persona choice —
  *and* differs from the answer to the same request with a random id.

Single-threaded, no extra connections. The world is built once per persona.
"""

from __future__ import annotations

import contextlib
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from django.apps import apps
from django.db import transaction
from django.db.models import Max
from django.test import Client
from django.urls import URLPattern, URLResolver, get_resolver, reverse

from app.accounts.enums import UserRole
from app.core.enums import Visibility
from app.documents.derivatives import DerivativeKind, DerivativeStatus, DocumentDerivative
from app.documents.models import Document, DocumentVersion
from app.matters.models import MatterAssignmentNotice
from app.matters.removal import removable_kinds
from app.workflow.models import MatterPlanStep, NextAction, OpinionFollowUp
from tests import factories
from tests.follow_ups import mark_sent
from tests.gate import PASSWORD, apply_shared_gate
from tests.test_read_side_existence_oracles import (  # noqa: F401 - `world` is a fixture
    HIDDEN_ACTION,
    HIDDEN_ENGAGEMENT,
    HIDDEN_FILE,
    HIDDEN_LINK_HOST,
    HIDDEN_OVERVIEW_HOST,
    HIDDEN_PHRASE,
    HIDDEN_SMAILY_HOST,
    HIDDEN_TITLE,
    add_restricted_children,
    add_restricted_matter,
    world,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def riigikogu_actions_switched_on(settings):
    """The sweep proves who may reach a route, so the Riigikogu routes are swept as
    they are once activated. Switched off they answer 404 to everybody before any
    read (docs/adr/0224 «What the switch disables»), which
    tests/test_riigikogu_disabled_boundaries.py holds on its own."""
    settings.RIIGIKOGU_MONITORING = True


#: Words that exist only on hidden records.
TOKENS = (
    HIDDEN_TITLE,
    HIDDEN_PHRASE,
    HIDDEN_ACTION,
    HIDDEN_ENGAGEMENT,
    HIDDEN_FILE,
    "salajane.pdf",
    HIDDEN_LINK_HOST,
    HIDDEN_OVERVIEW_HOST,
    HIDDEN_SMAILY_HOST,
)

FILE_ROUTES = {"documents:download", "documents:open", "documents:thumbnail"}

#: Routes with an id that is not a Matter's or a Matter's child's, and why the
#: sweep leaves them to their own tests.
NOT_MATTER_DATA = {
    # Accounts, 404 in every mode but local_password (tests/test_local_auth_*).
    "account_admin:detail": "accounts",
    "account_admin:send_link": "accounts",
    "account_admin:approve_and_activate": "accounts",
    "account_admin:cancel_invitation": "accounts",
    "account_admin:deactivate": "accounts",
    "account_admin:reactivate": "accounts",
    "account_admin:reset_second_factor": "accounts",
    "account_admin:change_email": "accounts",
    # The opinion archive and the historical review: department-wide records
    # with no visibility of their own (tests/test_opinion_archive_*,
    # tests/test_historical_*).
    "legacy_import:opinion_archive_detail": "archive",
    # A Postipoiss letter's pairing: the department's own outgoing letter, read
    # like the archive; a Teema it names is shown only through `visible_to`
    # (docs/adr/0216 §6, tests/test_postipoiss.py).
    "haldus:letters_decide": "archive",
    # One nightly register run: counts and errors of the whole watch; the
    # documents on it are read through `visible_to` (ADR 0217 §8).
    "haldus:register_watch_run": "register watch run",
    # AI abilised (docs/adr/0255): <helper> names one of the helpers' switches, not
    # a record; the page is the technical administrator's (may_open_system, 404
    # for everybody else; tests/test_ai_helpers_switches.py).
    "haldus:ai_helpers_save": "AI helper switch",
    "haldus:ai_helpers_run": "AI helper switch",
    # «Kinnita valitud» on Ootab otsust: <kind> names a list; the rows are in the body and each is
    # read again through `visible_to` (docs/adr/0283, tests/test_haldus_waiting.py).
    "haldus:waiting_confirm": "kind of suggestion",
    # A helper's proposal names its Teema; the page lists only sendable (never
    # «Piiratud») Teemad and is the technical administrator's alone (ADR 0255 §4).
    "haldus:ai_helpers_valdkond_decide": "AI helper proposal",
    "haldus:ai_helpers_survey_match_decide": "AI helper proposal",
    "haldus:ai_helpers_koda_said_decide": "AI helper proposal",
    # A virus check's answer about one content, not a document: the technical administrator's
    # alone, and a file the reader may not see is not named (ADR 0270, tests/test_file_scan.py).
    "haldus:file_scan_decide": "virus check answer",
    # A finished export: everything, for who administers accounts alone, with a fresh proof
    # (ADR 0268 §10, tests/test_haldus_export.py).
    "haldus:export_download": "full export",
    "haldus:export_delete": "full export",
    # Calling an update off: who administers accounts alone (ADR 0275,
    # tests/test_version_update_page.py).
    "haldus:version_update_cancel": "update request",
    # The same decision on the Teema's «AI» tab (ADR 0255, amendment 16.12.2026):
    # <helper> names a helper, not a record; the Teema in the path is read with
    # `get_visible_matter` first and the finding must be that Teema's, else 404
    # (tests/test_teema_ai_tab.py).
    "matters:matter_ai_decide": "AI helper proposal",
    # ADR 0264: the same route shape for a helper with its own section; the finding
    # is named in the body and must be that Teema's, else 404
    # (tests/test_ai_helper_outcomes_core.py).
    "matters:matter_ai_decide_key": "AI helper proposal",
    # The «AI» tab answers 404 unless a switched-on helper has a finding for the
    # Teema, so the world's owner cannot reach it; its visibility (the Teema read
    # with `get_visible_matter` first) is tested in tests/test_teema_ai_tab.py.
    "matters:matter_ai": "AI helper findings, drawn only while a helper is on",
    # «Küsi andmetelt» (docs/adr/0260): a question is its asker's own row; feedback
    # on anybody else's is refused (tests/test_stats_chat_card.py), and the chat
    # is off unless JURISTID_STATS_CHAT is set.
    "stats_chat:feedback": "the asker's own question",
    "stats_chat:state": "the asker's own question",
    "stats_chat:table_csv": "the asker's own question",
    "stats_chat:table_xlsx": "the asker's own question",
    "stats_chat:answer_xlsx": "the asker's own question",
    # tests/test_stats_chat_board.py holds the refusal of anybody else's.
    "stats_chat:pin": "the asker's own question",
    # A new-topic candidate: a draft in a public register that is no Teema yet;
    # a Teema it names is shown only through `visible_to` (ADR 0218).
    "register_watch:candidate_decide": "new-topic candidate",
    # A Government agenda item: public text; it acts only on an open Teema the
    # reader may see, else 404 (ADR 0219, amendment 2026-11-22).
    "register_watch:agenda_decide": "Government agenda item",
    # A Riigikogu invitation to koda: a public letter; a decision acts only on a
    # Teema the reader may see that follows the letter's bill, else 404, and the
    # Monitooring page names a Teema only through `visible_to` (ADR 0225 §6).
    "register_watch:riigikogu_decide": "Riigikogu invitation",
    # A model analysis of public Riigikogu text; a work-victory candidate is added
    # only on a Teema the reader may see that follows the bill (ADR 0227 §6).
    "register_watch:riigikogu_victory": "Riigikogu analysis",
    # A bill tie (`WatchTarget`): ended only when its Teema is visible to the reader,
    # else 404 (ADR 0224 §2).
    "register_watch:riigikogu_unlink": "Riigikogu bill tie",
    "legacy_import:opinion_archive_file": "archive",
    "legacy_import:opinion_archive_link": "archive",
    "legacy_import:review_decide": "historical review",
    "legacy_import:source_page": "historical source",
    "legacy_import:source_xml": "historical source",
    # A held original of that page: the link and the resource, both checked
    # against each other and the reader's scope (docs/adr/0208,
    # tests/test_onenote_shared_dossiers.py).
    "legacy_import:source_original": "historical source",
    # A person, not a Matter (tests/test_person_work*).
    "matters:person_work": "person",
    # A metric slug, not an id (tests/test_reporting_*).
    "reporting:export": "metric",
    # A chart's panel key, not an id: the file holds exactly what the page shows
    # this reader — the same `matter_facts(user)` scope — and is audited
    # (UX-005, docs/adr/0214 §8, tests/test_statistika_chart_downloads.py).
    "reporting:chart_svg": "chart",
    # A tile on «Minu statistika töölaud»: found among the signed-in person's own, 404
    # for anybody else's; its figures are read as that person (docs/adr/0281,
    # tests/test_statistics_board.py, tests/test_stats_chat_board.py).
    "reporting:board_tile": "own board",
    "reporting:board_rename": "own board",
    "reporting:board_resize": "own board",
    "reporting:board_move": "own board",
    "reporting:board_view": "own board",
    "reporting:board_tile_period": "own board",
    "reporting:board_remove": "own board",
    "reporting:chart_xlsx": "chart",
    # A block's metric key, not an id: the same read as the tab that draws it,
    # archive metrics withheld, audited (KO 17.12.2026,
    # tests/test_statistika_block_views.py).
    "reporting:block_csv": "metric",
    # Reference data: an institution, a tag or a vocabulary key — rows with no
    # visibility of their own, behind `reference.manage`, 404 for everybody
    # without it (docs/adr/0187, tests/test_reference_data_views.py).
    "reference_data:organisation": "reference data",
    "reference_data:organisation_rename": "reference data",
    "reference_data:organisation_alias_add": "reference data",
    "reference_data:organisation_alias_remove": "reference data",
    "reference_data:tag": "reference data",
    "reference_data:tag_edit": "reference data",
    "reference_data:tag_alias_add": "reference data",
    "reference_data:tag_alias_remove": "reference data",
    "reference_data:tag_merge": "reference data",
    "reference_data:tag_status": "reference data",
    "reference_data:vocabulary": "reference data",
    # An AI-prepared change's approval page (docs/adr/0189): a proposal belongs
    # to one person's MCP grant, not to a Matter's visibility, and answers one
    # generic 404 to every other persona, missing or not
    # (tests/test_mcp_write_approval.py).
    "mcp_writes:approve": "MCP proposal",
    # «Tagasiside» (docs/adr/0263): a comment about the app itself, keyed by its
    # own id; a Teema it names is context only and never read through it. Who
    # sees and changes one is tests/test_feedback.py.
    "feedback:screenshot": "app feedback",
    "feedback:set_status": "app feedback",
    "feedback:edit": "app feedback",
    "feedback:delete": "app feedback",
}

#: Routes that answer only the person a record is *addressed to*, so the
#: sweep's owner — who reads the hidden Teema but is not responsible for it —
#: rightly gets a 404. Still swept for every outsider persona; their own
#: positive cases are in tests/test_commencement_read_receipts.py.
PERSONAL_INBOX = {
    # «Märgi loetuks» / «Lükka edasi» on a commencement check are the reader's
    # own state since 2026-11-02 (ADR 0188 amendment): the prompt must be on
    # the reader's desk, or unowned and the reader a manager.
    "notifications:reminder_read": "the responsible person's own inbox",
    "notifications:defer": "the responsible person's own inbox",
    # «Märgi lugemata» undoes the same personal receipt (UI-01): the same gate.
    "notifications:reminder_unread": "the responsible person's own inbox",
    # «Lisa meeldetuletus» (2026-11-16): a reminder is its recipient's own row;
    # the swept id is never one, so it is a 404 for everybody, the owner too.
    "notifications:personal_read": "the recipient's own reminder",
    "notifications:personal_unread": "the recipient's own reminder",
    "notifications:personal_change": "the recipient's own reminder",
    "notifications:register_read": "the owner's own register notice (ADR 0217 §6)",
    "notifications:register_unread": "the owner's own register notice (ADR 0217 §6)",
    "notifications:candidates_read": "the recipient's own new-topics notice (ADR 0218 §7)",
    "notifications:candidates_unread": "the recipient's own new-topics notice (ADR 0218 §7)",
    "notifications:register_alert_read": "an administrator's own register alert (ADR 0278)",
    "notifications:register_alert_unread": "an administrator's own register alert (ADR 0278)",
    "notifications:personal_remove": "the recipient's own reminder",
    # «Minu vaated» (docs/adr/0222): a saved view is its owner's own row, keyed
    # by its own id; the swept id is a Matter's, never a view's, so it is a 404
    # for everybody, the owner too (tests/test_saved_register_views.py).
    "matters:rename_view": "the signed-in person's own saved view",
    "matters:remove_view": "the signed-in person's own saved view",
}

#: `<kind>` of `matters:remove_record` -> the world's key for a record of it.
REMOVABLE = {
    "sissekanne": "entry",
    "marge": "development",
    "kaasamine": "engagement",
    "seisukoht": "position",
    "ulevaade": "overview",
    "tahtaeg": "important_date",
    "joustumine": "effective_date",
    "toovoit": "work_victory",
    "menetluslink": "link",
}

#: A URL parameter -> the world's key for the object it names.
PARAMETER = {
    "matter_id": "matter",
    "entry_id": "entry",
    "engagement_id": "engagement",
    "position_id": "position",
    "development_id": "development",
    "link_id": "link",
    "overview_id": "overview",
    "submission_id": "submission",
    "step_id": "step",
    "notice_id": "notice",
    "follow_up_id": "follow_up",
    # A personal deadline notification (docs/adr/0198): the recipient's alone.
    "notification_id": "deadline_notification",
    # A «Muud tööd» page's own (docs/adr/0290).
    "year_id": "other_work_year",
    "row_id": "other_work_row",
    "other_id": "matter",
}

#: Objects that carry no visibility of their own: they are hidden exactly when
#: their Matter is. A notice is the recipient's alone, so it is hidden from
#: everybody the sweep sends.
OWN_VISIBILITY = {
    "matter": False,
    "step": False,
    # A sender/Valdkond proposal has no visibility of its own: it is exactly as
    # visible as its Teema (ADR 0215).
    "suggestion": False,
    # A register finding is exactly as visible as its Teema (ADR 0217).
    "finding": False,
    "notice": True,
    "deadline_notification": True,
}


#: Routes whose path parameter names no record, so there is nothing to hide
#: behind it and nothing for this sweep to cross.
NOT_A_RECORD = {
    # A calendar year: the public holidays are the same for every reader
    # (docs/adr/0197), and no Teema or child stands behind the number.
    "core:public_holidays",
}


def _routes() -> list[tuple[str, list[str]]]:
    found: list[tuple[str, list[str]]] = []

    def walk(patterns: Any, namespace: str | None) -> None:
        for pattern in patterns:
            if isinstance(pattern, URLResolver):
                walk(pattern.url_patterns, pattern.namespace or namespace)
            elif isinstance(pattern, URLPattern) and pattern.name:
                converters = getattr(pattern.pattern, "converters", {}) or {}
                if converters:
                    name = f"{namespace}:{pattern.name}" if namespace else pattern.name
                    found.append((name, sorted(converters)))

    walk(get_resolver().url_patterns, None)
    return [
        (name, params)
        for name, params in found
        if not name.startswith("admin:") and name not in NOT_A_RECORD
    ]


#: Routes that name a second record in the POST body rather than the path.
#: The sweep sends one of the world's own, so the owner's half reaches the view
#: rather than stopping at "which record?".
BODY = {
    "related_materials:link": {"teema": "other_matter"},
    "related_materials:unlink": {"teema": "other_matter"},
    "related_materials:add_background": {"liik": "=arvamus", "kandidaat": "submission"},
    "related_materials:remove_background": {"liik": "=arvamus", "kandidaat": "submission"},
    "related_materials:dismiss": {"liik": "=teema", "kandidaat": "other_matter"},
    "related_materials:restore": {"liik": "=teema", "kandidaat": "other_matter"},
}


def _field_names() -> list[str]:
    from app.matters.matter_edit_views import FIELD_SERVICES

    return sorted(FIELD_SERVICES)


@dataclass(frozen=True)
class Candidate:
    route: str
    kwargs: dict[str, str]
    #: The parameters whose object the denied personas may not see.
    hidden: frozenset[str]
    #: What a POST carries.
    data: tuple[tuple[str, str], ...] = ()


def _key_for(route: str, param: str) -> str | None:
    """Which object of the world a route's parameter names."""
    if param in PARAMETER:
        return PARAMETER[param]
    if param == "action_id":
        follow_up_routes = ("matters:check_follow_up", "matters:reschedule_follow_up")
        return "check" if route in follow_up_routes else "action"
    if param != "pk":
        return None
    namespace, name = route.split(":")
    if namespace in ("matters", "related_materials"):
        return "matter"
    if namespace == "other_work":
        return "other_work"
    if namespace == "submissions":
        return "submission"
    if namespace == "intelligence":
        return name.split("_", 1)[1]
    if route in ("documents:download", "documents:open"):
        return "version"
    if route == "documents:thumbnail":
        return "thumbnail"
    if namespace == "notifications":
        # «Kontrolli jõustumist» (docs/adr/0188): a reminder is derived from a
        # commencement and is exactly as visible as it.
        return "reminder"
    if namespace == "documents":
        return "document"
    # Ootab otsust (docs/adr/0283) reads each kind through `visible_to`; «saatja» stands for them.
    if route in ("reporting:classification_decide", "haldus:waiting_row"):
        return "suggestion"
    if route == "register_watch:decide":
        return "finding"
    if route in (
        "register_watch:phrase",
        "register_watch:dismiss_all",
        "register_watch:riigikogu_link",
    ):
        # «Otsingusõnad» name the Teema they search for (ADR 0217 §7); «Jäta kõik
        # vahele» the Teema whose waiting documents it skips (ADR 0219).
        return "matter"
    return None


def _candidates(route: str, params: list[str], objects: dict[str, Any]) -> list[Candidate]:
    expansions: list[dict[str, str]] = [{}]
    if "kind" in params:
        expansions = [{"kind": kind} for kind in REMOVABLE]
    if route == "haldus:waiting_row":
        expansions = [{"kind": "valdkond"}]
    if "field" in params:
        expansions = [{"field": field} for field in _field_names()]
    if "key" in params and route == "matters:rail_step_date":
        # `matters:rail_step_date`: a rail key names a phase of the file's
        # procedure, not an object — the Matter in the path is what is hidden.
        expansions = [{"key": "valitsus"}]
    out = []
    for fixed in expansions:
        kwargs = dict(fixed)
        hidden = set()
        for param in params:
            if param in fixed:
                continue
            key = REMOVABLE[fixed["kind"]] if param == "record_id" else _key_for(route, param)
            if key is None:
                raise AssertionError(f"{route}: no object for <{param}>; name it or sweep it")
            kwargs[param] = str(objects[key].pk)
            if objects["restricted_matter"] or OWN_VISIBILITY.get(key, True):
                hidden.add(param)
        data = tuple(
            (field, value[1:] if value.startswith("=") else str(objects[value].pk))
            for field, value in BODY.get(route, {}).items()
        )
        out.append(Candidate(route, kwargs, frozenset(hidden), data))
    return out


def _sweep_list(worlds: dict[str, dict[str, Any]]) -> list[tuple[str, Candidate]]:
    swept = []
    for route, params in _routes():
        if route in NOT_MATTER_DATA:
            continue
        for name, objects in worlds.items():
            swept.extend((name, candidate) for candidate in _candidates(route, params, objects))
    return swept


# ---------------------------------------------------------------------------
# The hidden world
# ---------------------------------------------------------------------------


def _thumbnail(version: DocumentVersion) -> DocumentDerivative:
    """The version's preview, made here if extraction drew none on this machine."""
    from django.core.files.base import ContentFile

    from app.documents.extraction.orchestrator import derivative_storage

    existing = (
        DocumentDerivative.objects.filter(
            version=version, kind=DerivativeKind.THUMBNAIL, status=DerivativeStatus.ACTIVE
        )
        .exclude(storage_key="")
        .first()
    )
    if existing is not None:
        return existing
    key = derivative_storage().save(
        f"sweep/{uuid.uuid4().hex}.png", ContentFile(b"\x89PNG\r\n\x1a\nsweep")
    )
    return DocumentDerivative.objects.create(
        version=version,
        kind=DerivativeKind.THUMBNAIL,
        generator="sweep",
        generator_version="1",
        status=DerivativeStatus.ACTIVE,
        storage_key=key,
    )


def _objects(matter: Any, made: dict[str, Any], world: dict[str, Any], *, restrict: bool):  # noqa: F811
    """One object of every kind a route can name, all of them on ``matter``."""
    owner = world["owner"]
    sent = mark_sent(matter, owner, [world["hidden_org"]], title=HIDDEN_PHRASE)
    follow_up = OpinionFollowUp.objects.get(submission=sent)
    check = NextAction.objects.get(follow_up=follow_up)
    if restrict:
        restricted = Visibility.RESTRICTED.value
        # The file first: final evidence may never be less restricted than its
        # submission (the database refuses the other order).
        Document.objects.filter(pk=sent.final_version.document_id).update(
            visibility_override=restricted
        )
        type(sent).objects.filter(pk=sent.pk).update(visibility_override=restricted)
        NextAction.objects.filter(pk=check.pk).update(visibility_override=restricted)
    model = apps.get_model
    effective_date = model("intelligence", "MatterEffectiveDate").objects.get(matter=matter)
    # An open seven-day prompt for the hidden commencement, as the generator
    # would have written it (docs/adr/0188).
    reminder = model("notifications", "CommencementReminder").objects.create(
        effective_date=effective_date,
        source_date=effective_date.date_value,
        stage="SEVEN_DAYS",
        due_on=effective_date.date_value - timedelta(days=7),
    )
    # A «Teadmiseks» deadline notice for the owner about the hidden Teema, as
    # the generator writes it (docs/adr/0198) — personal, so hidden from all.
    deadline_notification = model("notifications", "DeadlineNotification").objects.create(
        recipient=owner,
        matter=matter,
        category="COMMENCEMENT_CHECK",
        source_type="EFFECTIVE_DATE",
        source_id=effective_date.pk,
        source_date=effective_date.date_value,
        purpose="ADVANCE",
        offset_days=7,
        kind="INFO",
        due_on=effective_date.date_value - timedelta(days=7),
    )
    # A «Muud tööd» page (docs/adr/0290) hidden as a Teema is, in both worlds.
    work = model("matters", "Matter").all_objects.create(
        title=HIDDEN_TITLE, owner=owner, is_other_work=True, visibility=Visibility.RESTRICTED.value
    )
    year = model("other_work", "OtherWorkYear").objects.create(matter=work, label="2026")
    return {
        "other_work": work,
        "other_work_year": year,
        "other_work_row": model("other_work", "OtherWorkRow").objects.create(
            matter=work, year=year, text=HIDDEN_PHRASE
        ),
        "restricted_matter": not restrict,
        "matter": matter,
        "deadline_notification": deadline_notification,
        "other_matter": world["first"],
        "entry": model("matters", "Entry").objects.get(matter=matter, body__contains=HIDDEN_PHRASE),
        "engagement": model("matters", "MatterEngagement").objects.get(
            matter=matter, title__startswith=HIDDEN_ENGAGEMENT
        ),
        "position": made["position"],
        "development": made["development"],
        "link": made["link"],
        "overview": made["overview"],
        "submission": made["submission"],
        "document": made["document"],
        "version": made["version"],
        "thumbnail": _thumbnail(made["version"]),
        "action": NextAction.objects.get(matter=matter, text=HIDDEN_ACTION),
        "check": check,
        "follow_up": follow_up,
        "step": MatterPlanStep.objects.create(matter=matter, title="Sammu soovitus", position=0),
        "notice": MatterAssignmentNotice.objects.create(
            matter=matter, recipient=owner, assigned_by=world["colleague"]
        ),
        "important_date": model("intelligence", "MatterImportantDate").objects.get(
            matter=matter, title=HIDDEN_PHRASE
        ),
        "effective_date": effective_date,
        "reminder": reminder,
        "suggestion": model("reporting", "ClassificationSuggestion").objects.create(
            matter=matter, policy_area_keys=["maksud-ja-toll"], confidence="h", source="sweep"
        ),
        "work_victory": model("intelligence", "MatterWorkVictory").objects.get(
            matter=matter, title=HIDDEN_PHRASE
        ),
        "finding": model("register_watch", "WatchFinding").objects.create(
            target=model("register_watch", "WatchTarget").objects.create(
                matter=matter,
                source="HTM_REGISTER",
                identifier="973 SE",
                label="973 SE",
                origin="TITLE",
            ),
            matter=matter,
            external_id="doc:sweep",
            title=HIDDEN_PHRASE,
        ),
    }


@pytest.fixture
def hidden(world, capture_evidence, extract):  # noqa: F811
    restricted = add_restricted_matter(world, capture_evidence, extract)
    children = add_restricted_children(world, capture_evidence, extract)
    return {
        "restricted-matter": _objects(restricted["matter"], restricted, world, restrict=False),
        "restricted-children": _objects(children["matter"], children, world, restrict=True),
    }


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------

#: What may change during a denied request: nothing, in any of these.
WATCHED = (
    "matters.Matter",
    "matters.Entry",
    "matters.MatterEngagement",
    "matters.MatterExternalPosition",
    "matters.MatterProceduralDevelopment",
    "matters.MatterProceduralLink",
    "matters.MatterWebsiteOverview",
    "matters.MatterAssignmentNotice",
    "workflow.NextAction",
    "workflow.MatterPlanStep",
    "workflow.OpinionFollowUp",
    "documents.Document",
    "documents.DocumentVersion",
    "submissions.Submission",
    "intelligence.MatterImportantDate",
    "intelligence.MatterEffectiveDate",
    "intelligence.MatterWorkVictory",
    "notifications.CommencementReminder",
    "notifications.CommencementReminderPersonalState",
    "notifications.DeadlineNotification",
    "notifications.NotificationPreference",
    "notifications.NotificationSettings",
    "other_work.OtherWorkYear",
    "other_work.OtherWorkRow",
    "related_materials.MatterRelation",
    "audit.ChangeEvent",
)


def _fingerprint() -> list[tuple[str, int, Any]]:
    out = []
    for label in WATCHED:
        model = apps.get_model(label)
        stamp = "updated_at" if hasattr(model, "updated_at") else "created_at"
        row = model.objects.aggregate(last=Max(stamp))
        out.append((label, model.objects.count(), row["last"]))
    return out


def _body(response: Any) -> str:
    if getattr(response, "streaming", False):
        raw = b"".join(response.streaming_content)
    else:
        raw = response.content
    return raw.decode("utf-8", errors="replace")


def _call(client: Client, method: str, candidate: Candidate, kwargs: dict[str, str] | None = None):
    url = reverse(candidate.route, kwargs=kwargs or candidate.kwargs)
    if method == "post":
        return client.post(url, dict(candidate.data))
    return client.get(url)


def _is_quiet_refusal(response: Any, persona: str) -> bool:
    """A refusal that is the same whether or not the record exists."""
    if response.status_code in (404, 405):
        return True
    if persona == "gate" and response.status_code == 302:
        return response["Location"].startswith(reverse("accounts:choose_persona"))
    return False


def _random(candidate: Candidate) -> dict[str, str]:
    return {
        key: (str(uuid.uuid4()) if key in candidate.hidden else value)
        for key, value in candidate.kwargs.items()
    }


def _shape(response: Any) -> tuple[int, str]:
    location = response.get("Location", "") if response.status_code in (301, 302) else ""
    return response.status_code, location.split("?")[0]


def _denied(client: Client, persona: str, worlds: dict[str, dict[str, Any]]) -> tuple[int, list]:
    requests, problems = 0, []
    for world_name, candidate in _sweep_list(worlds):
        for method in ("get", "post"):
            before = _fingerprint() if method == "post" else None
            response = _call(client, method, candidate)
            requests += 1
            where = (persona, world_name, method, candidate.route, candidate.kwargs)
            body = _body(response)
            found = [token for token in TOKENS if token in body]
            if found:
                problems.append((*where, response.status_code, f"tokens {found}"))
            if candidate.route in FILE_ROUTES and response.status_code == 200:
                problems.append((*where, 200, "file served"))
            if response.status_code >= 500:
                problems.append((*where, response.status_code, "5xx"))
            if before is not None and _fingerprint() != before:
                problems.append((*where, response.status_code, "wrote"))
            if candidate.hidden and not _is_quiet_refusal(response, persona):
                other = _call(client, method, candidate, _random(candidate))
                requests += 1
                if _shape(other) != _shape(response):
                    problems.append(
                        (*where, response.status_code, f"random id answers {other.status_code}")
                    )
    return requests, problems


def _signed_in(user: Any) -> Client:
    client = Client()
    client.force_login(user)
    return client


def _persona(name: str, world: dict[str, Any], settings: Any) -> Client:  # noqa: F811
    if name == "gate":
        apply_shared_gate(settings)
        gate = Client()
        assert gate.post(reverse("accounts:shared_gate"), {"password": PASSWORD}).status_code == 302
        return gate
    if name == "collaborating_reader":
        reader = factories.UserFactory(role=UserRole.READER, display_name="Kaasatud Lugeja")
        own = factories.MatterFactory(owner=world["owner"], visibility=Visibility.RESTRICTED)
        own.collaborators.set([reader])
        return _signed_in(reader)
    return _signed_in(world[name])


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_every_id_route_is_swept_or_named():
    """A new route with an id is either filled from the world or named with a reason."""
    names = {route for route, _ in _routes()}
    assert set(NOT_MATTER_DATA) <= names, set(NOT_MATTER_DATA) - names
    assert set(REMOVABLE) == set(removable_kinds())

    class AnyRow(dict):
        def __missing__(self, key: str) -> Any:
            return type("Row", (), {"pk": uuid.uuid4()})()

    swept = _sweep_list({"any": AnyRow(restricted_matter=True)})  # raises on an unknown <param>
    assert {candidate.route for _, candidate in swept} == names - set(NOT_MATTER_DATA)


@pytest.mark.parametrize("persona", ["administrator", "gate"])
def test_no_hidden_id_reaches_anybody_outside(world, hidden, settings, persona):  # noqa: F811
    client = _persona(persona, world, settings)

    requests, problems = _denied(client, persona, hidden)

    assert requests > 2 * len(_sweep_list(hidden)) - 1
    assert problems == [], "\n".join(map(str, problems))


def _is_write_gated(candidate: Candidate) -> bool:
    """Whether the route's view is wrapped in `business_write_required`."""
    from urllib.parse import unquote

    from django.urls import resolve

    view = resolve(unquote(reverse(candidate.route, kwargs=candidate.kwargs))).func
    while view is not None:
        if view.__code__.co_qualname == "business_write_required.<locals>.wrapper":
            return True
        view = getattr(view, "__wrapped__", None)
    return False


@pytest.mark.parametrize("persona", ["reader", "collaborating_reader"])
def test_a_reader_reads_every_hidden_record_the_owner_reads(world, hidden, settings, persona):  # noqa: F811
    """docs/adr/0181: a READER is an authorized internal user.

    Every swept GET the owner is answered 200 on, the READER is answered 200 on
    too, with the same hidden tokens in the body — RESTRICTED is a label, not a
    boundary between the two. Write routes are not compared — their GET is the
    edit form, which a READER is refused because it still writes nothing
    (`business_write_required`) — so they are identified by that decorator.
    """
    owner = _signed_in(world["owner"])
    client = _persona(persona, world, settings)
    compared, mismatches = 0, []
    for world_name, candidate in _sweep_list(hidden):
        if _is_write_gated(candidate):
            continue
        as_owner = _call(owner, "get", candidate)
        if as_owner.status_code != 200:
            continue
        as_reader = _call(client, "get", candidate)
        compared += 1
        owner_tokens = [token for token in TOKENS if token in _body(as_owner)]
        reader_tokens = [token for token in TOKENS if token in _body(as_reader)]
        if as_reader.status_code != 200 or reader_tokens != owner_tokens:
            mismatches.append((world_name, candidate.route, as_reader.status_code))
    assert compared > 0
    assert mismatches == [], "\n".join(map(str, mismatches))


def test_the_sweep_ids_reach_their_records(world, hidden):  # noqa: F811
    """The owner gets no 404 on any swept request, so every id names a real record.

    Each POST runs inside a savepoint that is rolled back, so one route's write
    cannot change what the next one finds.
    """
    owner = _signed_in(world["owner"])
    misses = []
    for world_name, candidate in _sweep_list(hidden):
        for method in ("get", "post"):
            with contextlib.suppress(_RolledBack), transaction.atomic():
                response = _call(owner, method, candidate)
                if response.status_code == 404 and candidate.route not in PERSONAL_INBOX:
                    misses.append((world_name, method, candidate.route, candidate.kwargs))
                raise _RolledBack
    assert misses == [], "\n".join(map(str, misses))


class _RolledBack(Exception):
    pass
