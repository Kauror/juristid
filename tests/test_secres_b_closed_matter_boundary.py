"""Assessor B (WS1, 2026-10-29): every business write, fired at a CLOSED Matter.

`tests/test_closed_matter_stage_boundary.py` pins the stage door and
`tests/test_business_write_boundary.py` pins *who* may write; neither fires the
whole write matrix at a file that is shut. This does, as a SPECIALIST, reusing
that matrix and its world with every Matter closed first.

The rule is docs/adr/0075 §12 / 0076 §2: *closed → no new or advanced
canonical business content*, not *closed → immutable*. So the assertion has
two halves:

* every route **not** named in `CORRECTIONS_ALLOWED_WHEN_CLOSED` must leave its
  probe and the audit trail exactly as they were;
* the routes that are named there are the ones the product documents as
  corrections, personal data or work that is not bound to the Matter's state.
  Each entry carries the place that says so. A new route that writes on a
  closed Matter fails here until somebody writes its reason down.

Observed on main 359e34bf (assessor B's probe): 11 of 78 matrix rows change
state on a closed Matter; all 11 are documented below. Status: boundary
verified sound; three entries are raised as owner questions in
WS1B-FINDINGS (response deadline, published-overview link, suggestion
dismissals) because their closed-Matter behaviour is stated only in code.
r101: the response deadline is settled — refused on a closed Teema (audit r99
FUNA-03 / HR-07, docs/adr/0135 amendment of 2026-11-29).
"""

from __future__ import annotations

import pytest

from app.audit.models import ChangeEvent
from app.matters.closure_services import close_matter
from app.matters.models import Matter
from app.other_work.services import end_work
from tests import factories
from tests.test_business_write_boundary import WRITE_ROUTES, _build_world, _post

pytestmark = pytest.mark.django_db

#: (route name, label) -> where the closed-Matter behaviour is decided.
CORRECTIONS_ALLOWED_WHEN_CLOSED: dict[tuple[str, str], str] = {
    # Not bound to any Matter's state.
    ("matters:matter_create", "Uus teema"): "creates a new Matter",
    ("matters:intake_stage", "Uus teema: faili ettevalmistamine"): "staging session, no Matter",
    ("other_work:create", "Uus töö"): "creates a new page",
    # «Ava uuesti» is how an ended page is opened again (docs/adr/0290).
    ("other_work:reopen", "Töö avamine uuesti"): "app/other_work/services.py `reopen_work`",
    # Personal data, outside the business-write boundary.
    ("matters:save_note", "Isikliku märkme salvestamine"): "docs/adr/0076 §6 «Personal notes»",
    # Documented corrections on a closed file. («Arvamuse tähtaja määramine»
    # left this list in r101: a new or moved opinion deadline on a closed Teema
    # is refused, as MCP refuses it — audit r99 FUNA-03 / HR-07, docs/adr/0135
    # amendment of 2026-11-29 — so the first test now holds it to «no write».)
    ("matters:correct_website_overview", "Ülevaate / uudise lingi parandamine"): (
        "app/matters/website_overview_services.py `correct_website_overview_link`: «Allowed on "
        "a closed Matter, and that is the point»"
    ),
    ("submissions:metadata", "Arvamuse märksõnad ja seosed"): (
        "app/submissions/views.py `metadata`; docs/adr/0075 §12, 0093 §3"
    ),
    ("submissions:withdraw", "Arvamuse tagasivõtmine"): (
        "app/submissions/services.py `withdraw_submission`: «A closed Matter may be "
        "corrected this way»"
    ),
    # r104 J-05 (#776, docs/adr/0214 §6 amendment): «Registreeriti ekslikult» is the
    # same kind of correction as a withdrawal — it changes only the opinion's status
    # and records the reason, and mistaken registrations (Postipoiss letters,
    # duplicates) sit mostly on closed Teemad; UI corrections of a closed Teema are
    # historical fixes (owner decisions r103, FUNA-03 remainder «keep»).
    ("submissions:void_registration", "Arvamuse ekslik registreerimine"): (
        "app/submissions/services.py `void_mistaken_registration`: «A closed Matter may "
        "be corrected this way, as with a withdrawal»"
    ),
    ("matters:add_working_document", "Töödokumendi lisamine"): (
        "docs/adr/0076 §6 «Working documents»: a SharePoint reference stays available"
    ),
    ("related_materials:dismiss", "Soovituse peitmine"): (
        "app/related_materials/services.py `_lock_pair(require_open=False)`"
    ),
    ("related_materials:restore", "Soovituse taastamine"): (
        "app/related_materials/services.py `_lock_pair(require_open=False)`"
    ),
    # Filing a past Teema under its sender and Valdkond describes the record;
    # it adds no new content, and most proposals are on closed Teemad
    # (docs/adr/0215 §5). «Kinnita kõik» uses the same service; in this matrix
    # it finds the proposal already decided by the row above.
    ("reporting:classification_decide", "Saatja ja valdkonna kinnitamine"): (
        "docs/adr/0215 §5: classification is a correction, allowed on a closed Teema"
    ),
    # A historical letter belongs to the closed Teema it was sent on; pairing it
    # records what was sent, it is not new work (docs/adr/0216 §6).
    ("haldus:letters_decide", "Ajaloolise kirja otsus"): (
        "docs/adr/0216 §6: a historical letter is paired with a closed Teema by design"
    ),
    # «Anna üle…» (owner, 2026-12-14) hands each Teema over through the same
    # `assign_matter` as the Teema header, one Teema at a time.
    ("matters:bulk_handover", "Teemade üleandmine korraga"): (
        "app/matters/assignment_services.py `assign_matter`: «A closed Matter may still "
        "change hands»"
    ),
}


@pytest.fixture
def closed_world():
    world = _build_world()
    author = world["author"]
    for matter in Matter.objects.all():
        if matter.is_open:
            close_matter(
                matter=matter, actor=author, disposition="COMPLETED", follow_ups_confirmed=True
            )
    end_work(work=world["work"], actor=author)
    assert not Matter.with_other_work.filter(is_open=True).exists()
    return world


def test_the_allowed_list_names_only_matrix_rows():
    rows = {(route.name, route.label) for route in WRITE_ROUTES}
    unknown = set(CORRECTIONS_ALLOWED_WHEN_CLOSED) - rows
    assert not unknown, unknown


def test_no_new_business_content_lands_on_a_closed_matter(client, closed_world):
    client.force_login(factories.UserFactory())
    moved = []
    for route in WRITE_ROUTES:
        key = (route.name, route.label)
        before = route.probe(closed_world)
        events = ChangeEvent.objects.count()
        response = _post(client, route, closed_world)
        assert response.status_code < 500, key
        changed = route.probe(closed_world) != before or ChangeEvent.objects.count() != events
        if changed and key not in CORRECTIONS_ALLOWED_WHEN_CLOSED:
            moved.append((*key, response.status_code))
    assert moved == [], "\n".join(map(str, moved))


def test_the_documented_exceptions_still_write_on_a_closed_matter(client, closed_world):
    """The other half: an entry above that no longer writes is a stale reason."""
    client.force_login(factories.UserFactory())
    stale = []
    for route in WRITE_ROUTES:
        key = (route.name, route.label)
        if key not in CORRECTIONS_ALLOWED_WHEN_CLOSED:
            continue
        before = route.probe(closed_world)
        events = ChangeEvent.objects.count()
        _post(client, route, closed_world)
        if route.probe(closed_world) == before and ChangeEvent.objects.count() == events:
            stale.append(key)
    assert stale == [], stale
