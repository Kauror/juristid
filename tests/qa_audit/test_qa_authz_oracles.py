"""QA authz (2026-10-14): existence oracles over the surfaces added since the last audits.

`tests/test_read_side_existence_oracles.py` already proves, for READER and
ADMINISTRATOR, that a hidden RESTRICTED Matter or a NORMAL Matter carrying
RESTRICTED children of every kind changes nothing those two receive on the
register, the Matter page, search and Statistika. Three things it does not do,
and this file adds:

1. **The newer surfaces** (ADR 0150-0161): the Jõustumised list and calendar,
   `Kõik muudatused`, the management metric lists (`/statistika/loend/`) and
   their CSV, the submission list's month windows, and every link the
   Statistika and register pages themselves draw (harvested, not guessed).
2. **The shared-gate reader with no persona** (`DepartmentViewer`). It reaches
   every `@gate_required` page — all of Statistika, Arvamused, Osakond and the
   document routes — and the existing oracle never runs as it.
3. **A READER who participates in one RESTRICTED Matter** (the
   "restricted-record permission" persona): participation in one file must not
   widen what they learn about another.

Same harness, same two worlds, same comparison: everything captured before the
hidden record is added must be byte-identical after it (CSRF normalised).

Since docs/adr/0181 a READER (collaborating or not) reads RESTRICTED work like its
owner, and a persona-less gate session reads nothing — it is sent to the persona
chooser. The oracle's adversary is now an outsider: an ADMINISTRATOR without a
grant, and the persona-less gate session.
"""

from __future__ import annotations

import re
from datetime import timedelta
from urllib.parse import urlsplit

import pytest
from django.test import Client
from django.urls import reverse

from app.accounts.enums import UserRole
from app.core.enums import Visibility
from tests import factories
from tests.gate import PASSWORD, apply_shared_gate
from tests.test_read_side_existence_oracles import (  # noqa: F401 - fixture re-export
    HIDDEN_ACTION,
    HIDDEN_PHRASE,
    HIDDEN_TITLE,
    HIDDEN_WORLDS,
    SHARED_WORD,
    _capture,
    _differences,
    add_restricted_matter,
    surfaces,
    world,
)

pytestmark = pytest.mark.django_db


def add_restricted_related_link(world, capture_evidence, extract):  # noqa: F811
    """A RESTRICTED Matter linked (Seotud teemad, ADR 0150) to a visible one,
    through the canonical service, so both files get their history rows."""
    from app.related_materials.services import link_related_matters

    hidden = add_restricted_matter(world, capture_evidence, extract)
    link_related_matters(matter=world["first"], other=hidden["matter"], actor=world["owner"])
    return hidden


def add_restricted_initiative(world, capture_evidence, extract):  # noqa: F811
    """A RESTRICTED Koja ettepanek (ADR 0151): track «Koja algatus», no Saabus,
    with a sent opinion — the population the initiative statistics read."""
    from app.matters.models import Matter
    from app.workflow.enums import Track

    hidden = add_restricted_matter(world, capture_evidence, extract)
    Matter.objects.filter(pk=hidden["matter"].pk).update(
        track=Track.KODA_INITIATIVE, received_date=None
    )
    return hidden


def add_restricted_round_reply(world, capture_evidence, extract, *, legacy=False):  # noqa: F811
    """A reply and its file under a RESTRICTED Kaasamine on a *visible* Matter.

    The derived-record shape of QA-AUTHZ-01 (ADR 0162): a restricted child of a
    visible Matter (the round) and a record derived from it (the reply, its
    file), written through the canonical services. ``legacy`` resets the reply
    and its file to the NORMAL columns the code before ADR 0162 wrote, so the
    oracle proves the read-time half on old rows too.
    """
    from django.core.files.uploadedfile import SimpleUploadedFile

    from app.documents.models import Document
    from app.matters.enums import EngagementKind, ExternalPositionProvenance
    from app.matters.models import MatterEngagement, MatterExternalPosition
    from app.matters.workspace import add_matter_external_position

    matter = world["host"]
    round_ = MatterEngagement.objects.create(
        matter=matter,
        kind=EngagementKind.EMAIL_CAMPAIGN,
        title=f"{HIDDEN_ACTION} kaasamine",
        created_by=world["owner"],
        lifecycle_tracked=True,
        visibility_override=Visibility.RESTRICTED,
    )
    reply = add_matter_external_position(
        matter=matter,
        author=world["owner"],
        organisation=world["hidden_org"],
        provenance=ExternalPositionProvenance.RECEIVED.value,
        summary=f"{HIDDEN_PHRASE} {SHARED_WORD}",
        stated_on=world["today"],
        engagement=round_,
        uploads=[
            SimpleUploadedFile(
                f"{HIDDEN_PHRASE}-vastus.pdf", b"%PDF-1.4 vastus", content_type="application/pdf"
            )
        ],
    ).record
    if legacy:
        MatterExternalPosition.objects.filter(pk=reply.pk).update(visibility_override="")
        Document.objects.filter(links__external_position=reply).update(visibility_override="")
    return {"matter": matter, "round": round_, "reply": reply}


def add_legacy_restricted_round_reply(world, capture_evidence, extract):  # noqa: F811
    return add_restricted_round_reply(world, capture_evidence, extract, legacy=True)


#: The two hidden worlds of the existing oracle, plus those built on the newer
#: features and the derived records of a restricted round (ADR 0162). Kept local
#: so the original file stays untouched.
ALL_HIDDEN = {
    **HIDDEN_WORLDS,
    "restricted-related-link": add_restricted_related_link,
    "restricted-initiative": add_restricted_initiative,
    "restricted-round-reply": add_restricted_round_reply,
    "legacy-restricted-round-reply": add_legacy_restricted_round_reply,
}

#: Link prefixes worth following from the Statistika and register pages. The
#: rest of the application is already in `surfaces`.
HARVEST_PREFIXES = ("/statistika/", "/teemad/?", "/arvamused/", "/osakond/")
HARVEST_LIMIT = 160
HREF = re.compile(r'href="([^"#]+)')


def newer_surfaces(world) -> list[str]:  # noqa: F811
    today = world["today"]
    register = reverse("matters:matter_list")
    month = today.strftime("%Y-%m")
    next_month = (today.replace(day=1) + timedelta(days=32)).strftime("%Y-%m")
    first = world["first"]
    host = world["host"]
    urls = [
        # Jõustumised (ADR 0158): the list and the calendar over the register.
        register + "?joustumine=on&vaade=joustumised",
        register + "?joustumine=on&vaade=joustumised&olek=koik",
        register + "?joustumine=on&vaade=joustumised&joustumised_koik=jargmised",
        register + "?joustumine=on&vaade=joustumised&joustumiste_jarjestus=teema",
        register + f"?joustumine=on&vaade=kalender&kuu={month}",
        register + f"?joustumine=on&vaade=kalender&kuu={next_month}",
        register + "?joustumine=puudub",
        register
        + f"?joustub_alates={today.isoformat()}"
        + f"&joustub_kuni={(today + timedelta(days=40)).isoformat()}&vaade=joustumised",
        register + "?andmed=paris",
        register + "?andmed=paris&olek=koik",
        # Kõik muudatused (ADR 0092) on both visible files.
        reverse("matters:matter_changes", kwargs={"pk": first.pk}),
        reverse("matters:matter_changes", kwargs={"pk": host.pk}),
        # Osakond, Muudatused (ADR 0159) — 404 for everybody here, must stay so.
        reverse("matters:department_changes"),
        # Statistika windows and lists (ADR 0160).
        reverse("reporting:submissions") + f"?aasta={today.year}",
        reverse("reporting:submissions") + f"?aasta={today.year}&kuu={today.month}",
        reverse("reporting:dashboard") + f"?periood=aasta&aasta={today.year}",
        reverse("reporting:activity") + f"?aasta={today.year}",
        reverse("reporting:matters") + f"?aasta={today.year}",
        reverse("reporting:dashboard") + "?andmed=paris",
    ]
    return urls


def harvest(client: Client, seeds: list[str]) -> list[str]:
    found: list[str] = []
    seen = set(seeds)
    for url in seeds:
        response = client.get(url)
        if response.status_code != 200 or getattr(response, "streaming", False):
            continue
        for href in HREF.findall(response.content.decode()):
            href = href.replace("&amp;", "&")
            if urlsplit(href).netloc:
                continue
            if not href.startswith(HARVEST_PREFIXES) or href in seen:
                continue
            if urlsplit(href).path.endswith(".xlsx"):
                continue  # not text; it holds the table of the page it stands on
            seen.add(href)
            found.append(href)
            if len(found) >= HARVEST_LIMIT:
                return found
    return found


def _signed_in(user) -> Client:
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def collaborating_reader(world):  # noqa: F811
    """A READER who is a collaborator on one RESTRICTED Matter of their own."""
    reader = factories.UserFactory(role=UserRole.READER, display_name="Lugeja Kaastöötaja")
    own = factories.MatterFactory(
        title="Lugeja enda piiratud teema",
        owner=world["owner"],
        visibility=Visibility.RESTRICTED,
        reference_year=2099,
        reference_number=777,
        received_date=world["today"],
        response_deadline=world["today"],
    )
    own.collaborators.set([reader])
    return reader, own


def _all_urls(world, client_for_harvest: Client) -> list[str]:  # noqa: F811
    base = surfaces(world) + newer_surfaces(world)
    seeds = [
        reverse("reporting:dashboard"),
        reverse("reporting:matters"),
        reverse("reporting:activity"),
        reverse("reporting:submissions"),
        reverse("reporting:quality"),
        reverse("matters:matter_list") + "?joustumine=on&vaade=joustumised",
        reverse("matters:department"),
    ]
    harvested = harvest(client_for_harvest, seeds)
    # Non-vacuity: the crawl must actually reach the ADR 0160 metric lists.
    assert any("naitaja=" in url for url in harvested), harvested[:20]
    assert len(harvested) >= 20, harvested
    print(f"harvested {len(harvested)} links")
    return base + harvested


def _assert_nothing_moved(before, after, persona: str) -> None:
    for url, (_status, _location, body) in after.items():
        for token in (HIDDEN_TITLE, HIDDEN_PHRASE, HIDDEN_ACTION):
            if token in url:
                continue
            assert token not in body, f"{token} reached {persona} on {url}"
    assert _differences(before, after) == ""


@pytest.mark.parametrize("hidden", list(ALL_HIDDEN))
def test_outsider_newer_surfaces_do_not_move(world, capture_evidence, extract, hidden):  # noqa: F811
    """An ADMINISTRATOR without a grant learns nothing (docs/adr/0181: was READER)."""
    client = _signed_in(world["administrator"])
    urls = _all_urls(world, _signed_in(world["owner"]))

    before = _capture(client, urls)
    ALL_HIDDEN[hidden](world, capture_evidence, extract)
    after = _capture(client, urls)

    _assert_nothing_moved(before, after, "administrator")


@pytest.mark.parametrize("hidden", list(ALL_HIDDEN))
def test_collaborating_reader_reads_another_file_as_its_owner_does(
    world,  # noqa: F811
    collaborating_reader,
    capture_evidence,
    extract,
    hidden,
):
    """docs/adr/0181: participation no longer decides reading — the READER sees
    another file's restricted work exactly as that file's owner does."""
    reader, own = collaborating_reader
    client = _signed_in(reader)
    owner = _signed_in(world["owner"])
    urls = _all_urls(world, owner) + [  # noqa: RUF005
        reverse("matters:matter_detail", kwargs={"pk": own.pk}),
    ]

    before = _capture(client, urls)
    assert before[reverse("matters:matter_detail", kwargs={"pk": own.pk})][0] == 200
    ALL_HIDDEN[hidden](world, capture_evidence, extract)
    after = _capture(client, urls)

    assert _differences(before, after) != ""
    search = reverse("search:search")
    for term in (HIDDEN_PHRASE, HIDDEN_TITLE):
        url = f"{search}?q={term}"
        owners = owner.get(url).content.decode()
        for token in (HIDDEN_TITLE, HIDDEN_PHRASE):
            assert (token in after[url][2]) == (token in owners), (url, token)
    assert HIDDEN_PHRASE in after[f"{search}?q={HIDDEN_PHRASE}"][2]


@pytest.fixture
def department_viewer(settings, world):  # noqa: F811
    """A client past the shared gate that has chosen no persona."""
    apply_shared_gate(settings)
    client = Client()
    response = client.post(reverse("accounts:shared_gate"), {"password": PASSWORD})
    assert response.status_code == 302
    return client


@pytest.mark.parametrize("hidden", list(ALL_HIDDEN))
def test_department_viewer_gate_surfaces_do_not_move(
    world,  # noqa: F811
    department_viewer,
    capture_evidence,
    extract,
    hidden,
):
    # The persona-less session reaches no business page since docs/adr/0181, so
    # the links are harvested as the owner, through the same gate.
    owner = Client()
    owner.post(reverse("accounts:shared_gate"), {"password": PASSWORD})
    owner.post(reverse("accounts:act_as"), {"user_id": str(world["owner"].pk)})
    urls = _all_urls(world, owner)

    before = _capture(department_viewer, urls)
    statistika = {u: before[u] for u in urls if u.startswith("/statistika/")}
    assert statistika
    chooser = reverse("accounts:choose_persona")
    for url, (status, location, _body) in statistika.items():
        assert status == 302, (url, status)
        assert location.startswith(chooser), (url, location)
    ALL_HIDDEN[hidden](world, capture_evidence, extract)
    after = _capture(department_viewer, urls)

    _assert_nothing_moved(before, after, "department viewer")


def test_department_viewer_must_choose_a_persona_before_the_gate_pages(world, department_viewer):  # noqa: F811
    """docs/adr/0181: no persona, no business page; with one, the pages are useful."""
    sent = reverse("submissions:sent")
    download_url = reverse(
        "documents:download", kwargs={"pk": world["document"].versions.first().pk}
    )
    chooser = reverse("accounts:choose_persona")
    for url in (sent, download_url):
        response = department_viewer.get(url)
        assert response.status_code == 302, url
        assert response["Location"].startswith(chooser), url
        assert "Avalik arvamus" not in response.content.decode()

    chosen = department_viewer.post(reverse("accounts:act_as"), {"user_id": world["owner"].pk})
    assert chosen.status_code == 302
    assert "Avalik arvamus" in department_viewer.get(sent).content.decode()
    assert department_viewer.get(download_url).status_code == 200


def test_the_lawyers_see_the_restricted_related_link(world, capture_evidence, extract):  # noqa: F811
    """Allowed half of the related-link world: the file's lawyers see the link."""
    hidden = add_restricted_related_link(world, capture_evidence, extract)
    body = (
        _signed_in(world["owner"])
        .get(
            reverse("related_materials:section", kwargs={"pk": world["first"].pk}),
            HTTP_HX_REQUEST="true",
        )
        .content.decode()
    )
    assert hidden["matter"].title[:20] in body


@pytest.mark.parametrize("legacy", [False, True])
def test_the_lawyers_see_the_restricted_round_reply(world, capture_evidence, extract, legacy):  # noqa: F811
    """Allowed half of the derived-record worlds (ADR 0162): the oracle is not vacuous."""
    add_restricted_round_reply(world, capture_evidence, extract, legacy=legacy)
    client = _signed_in(world["owner"])
    detail = client.get(reverse("matters:matter_detail", kwargs={"pk": world["host"].pk}))
    assert HIDDEN_PHRASE in detail.content.decode()
    documents = client.get(reverse("matters:matter_documents", kwargs={"pk": world["host"].pk}))
    assert f"{HIDDEN_PHRASE}-vastus.pdf" in documents.content.decode()
