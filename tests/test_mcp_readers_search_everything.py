"""`search_everything`: one question across every kind of record (docs/adr/0247).

It rides the ranked index (authorized in its own queryset) and adds Monitooring draft candidates
for callers the page is open to. Held here: it returns `search_records`' rows, a record the caller
may not read is not found, the candidates follow the page's audience rule (head, or everybody
once the head opened it), and the date filter and sort act on the records' own dates.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from app.matters.entry_services import add_entry
from app.matters.models import Matter
from app.mcp_server import readers
from app.mcp_server.readers import InvalidArgument, NotFound
from app.register_watch import candidate_notices
from app.register_watch.models import (
    Relevance,
    TopicCandidate,
    WatchFinding,
    WatchSource,
    WatchTarget,
)
from app.search.indexing import rebuild_all
from app.workflow.enums import Disposition
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def public_origin(settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"


def _matter(owner, title, **extra):
    extra.setdefault("received_date", None)
    return factories.MatterFactory(owner=owner, title=title, **extra)


def _candidate(title):
    return TopicCandidate.objects.create(title=title, match_key=title.lower())


def _titles(answer):
    return [row["title"] for row in answer["results"]]


def test_it_returns_the_same_rows_as_search_records(specialist):
    matter = _matter(specialist, "Pakendiseaduse muutmine")
    add_entry(matter=matter, body="<p>Pakendiseadus vajab arutelu</p>", author=specialist)
    rebuild_all()

    everything = readers.search_everything(specialist, "pakendiseadus")
    records = readers.search_records(specialist, "pakendiseadus")

    assert everything["total"] == records["total"] >= 1
    assert everything["results"] == records["results"]
    assert everything["page"] == 1 and everything["per_page"] == 20
    assert everything["filters"]["sort"] == "relevance"


def test_a_user_who_reads_no_business_content_is_told_nothing(administrator):
    with pytest.raises(NotFound):
        readers.search_everything(administrator, "pakend")


def test_kinds_narrow_the_search(specialist):
    matter = _matter(specialist, "Pakendiseaduse muutmine")
    add_entry(matter=matter, body="<p>Pakendiseadus: märge</p>", author=specialist)
    rebuild_all()

    only_entries = readers.search_everything(specialist, "pakendiseadus", kinds=["ENTRY"])

    assert only_entries["results"]
    assert {row["source_kind"] for row in only_entries["results"]} == {"ENTRY"}


def _entries(specialist, matter, count):
    """`count` entries about energeetika, one a day going back; the newest say it least."""
    now = timezone.now()
    for n in range(count):
        filler = "energeetika " * (count - n)
        add_entry(
            matter=matter,
            body=f"<p>{filler}</p>",
            author=specialist,
            occurred_at=now - timedelta(days=n),
        )


def test_the_date_range_is_applied_before_the_cap(specialist, monkeypatch):
    # 15 matches, a pool of 10, and the newest entries are the least relevant ones: a range
    # applied after the cut would lose them.
    monkeypatch.setattr(readers, "EVERYTHING_POOL", 10)
    _entries(specialist, _matter(specialist, "Energeetika arutelu"), 15)
    rebuild_all()
    cutoff = (timezone.localdate() - timedelta(days=2)).isoformat()

    answer = readers.search_everything(specialist, "energeetika", kinds=["ENTRY"], since=cutoff)

    assert answer["total"] == 3
    assert {row["source_date"]["date"] for row in answer["results"]} >= {cutoff}
    assert all(row["source_date"]["date"] >= cutoff for row in answer["results"])
    assert answer["pool_limit_reached"] is False


def test_sort_by_date_is_truly_newest_first_before_the_cap(specialist, monkeypatch):
    monkeypatch.setattr(readers, "EVERYTHING_POOL", 10)
    _entries(specialist, _matter(specialist, "Energeetika arutelu"), 15)
    rebuild_all()
    newest_ten = [(timezone.localdate() - timedelta(days=n)).isoformat() for n in range(10)]

    answer = readers.search_everything(specialist, "energeetika", kinds=["ENTRY"], sort="date")
    second = readers.search_everything(
        specialist, "energeetika", kinds=["ENTRY"], sort="date", page=2
    )

    days = [r["source_date"]["date"] for r in answer["results"] + second["results"]]
    assert days == newest_ten
    assert answer["pool_limit_reached"] is True and "100" not in answer["pool_limit_note"]


# -- draft candidates follow the Monitooring page's audience ------------------------------------


def test_the_head_finds_draft_candidates(department_head):
    _candidate("Pakendiseaduse muutmise eelnõu")

    answer = readers.search_everything(department_head, "pakendiseaduse eelnõu")

    row = next(r for r in answer["results"] if r["source_kind"] == "DRAFT_CANDIDATE")
    assert row["title"] == "Pakendiseaduse muutmise eelnõu"
    assert row["url"].startswith("https://juristid.example.test/")
    assert "model_assessment" in row


@pytest.mark.parametrize("who", ["specialist", "reader"])
def test_others_get_no_draft_candidates_until_the_head_opens_the_page(request, who):
    user = request.getfixturevalue(who)
    _candidate("Pakendiseaduse muutmise eelnõu")

    closed = readers.search_everything(user, "pakendiseaduse eelnõu")
    assert "DRAFT_CANDIDATE" not in {r["source_kind"] for r in closed["results"]}
    asked = readers.search_everything(user, "pakendiseaduse", kinds=["DRAFT_CANDIDATE"])
    assert asked["results"] == [] and asked["total"] == 0

    candidate_notices.set_everyone(True)
    opened = readers.search_everything(user, "pakendiseaduse eelnõu")
    assert "DRAFT_CANDIDATE" in {r["source_kind"] for r in opened["results"]}


# -- malformed arguments ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"kinds": ["NOPE"]},
        {"kinds": []},
        {"kinds": "ENTRY"},
        {"sort": "alphabetical"},
        {"since": "nonsense"},
        {"since": "2026-12-05", "until": "2026-12-01"},
        {"page": 6},
        {"page": 0},
    ],
)
def test_malformed_arguments_are_refused(specialist, kwargs):
    with pytest.raises(InvalidArgument):
        readers.search_everything(specialist, "pakend", **kwargs)


# -- register findings follow get_matter's rule --------------------------------------------------


def _finding(matter, title, **kwargs):
    target = WatchTarget.objects.get_or_create(
        matter=matter,
        source=WatchSource.ADR_MKM,
        identifier="x",
        defaults={"origin": "PHRASE", "label": "pakend"},
    )[0]
    kwargs.setdefault("external_id", title)
    return WatchFinding.objects.create(target=target, matter=matter, title=title, **kwargs)


def test_pending_findings_are_found_and_labelled_not_facts(specialist, other_specialist, reader):
    matter = _matter(specialist, "Pakendiseaduse muutmine")
    _finding(
        matter,
        "Pakendiseaduse eelnõu kooskõlastus",
        occurred_on=timezone.localdate(),
        relevance=Relevance.RELEVANT,
        url="https://adr.example.test/doc/1",
    )
    _finding(matter, "Pakendiseaduse tähtsusetu kiri", relevance=Relevance.UNRELATED)

    for caller in (specialist, other_specialist, reader):
        answer = readers.search_everything(caller, "pakendiseaduse", kinds=["REGISTER_FINDING"])
        [row] = answer["results"]
        assert row["title"] == "Pakendiseaduse eelnõu kooskõlastus"
        assert row["is_fact"] is False and row["matter"]["reference"] == matter.display_reference
        readers.resolve_matter(caller, row["matter"]["id"])


def test_a_closed_matters_findings_are_not_listed(specialist):
    matter = _matter(specialist, "Suletud teema")
    Matter.objects.filter(pk=matter.pk).update(
        is_open=False, closed_at=timezone.now(), disposition=Disposition.COMPLETED
    )
    _finding(matter, "Pakendiseaduse kiri")

    assert readers.search_everything(specialist, "pakendiseaduse")["results"] == []


# -- Riigikogu invitations follow the Monitooring page's audience ------------------------------


def _invitation(title):
    import uuid

    from app.riigikogu.models import Invitation, ParliamentDocument

    document = ParliamentDocument.objects.create(
        uuid=uuid.uuid4(),
        title=title,
        first_seen_at=timezone.now(),
        last_seen_at=timezone.now(),
        registered_on=timezone.localdate(),
    )
    return Invitation.objects.create(document=document, committee="Majanduskomisjon")


def test_riigikogu_invitations_follow_the_page_audience(department_head, specialist):
    _invitation("Pakendiseaduse muutmise eelnõu arvamuse küsimine")

    head = readers.search_everything(
        department_head, "pakendiseaduse", kinds=["RIIGIKOGU_INVITATION"]
    )
    closed = readers.search_everything(specialist, "pakendiseaduse", kinds=["RIIGIKOGU_INVITATION"])
    assert [r["source_kind"] for r in head["results"]] == ["RIIGIKOGU_INVITATION"]
    assert head["results"][0]["snippet"].startswith("Majanduskomisjon")
    assert closed["results"] == []

    candidate_notices.set_everyone(True)
    opened = readers.search_everything(specialist, "pakendiseaduse", kinds=["RIIGIKOGU_INVITATION"])
    assert len(opened["results"]) == 1


def _archive_letter(kirja_id, *, title, body):
    """A Postipoiss letter with its file in the opinions archive (the projection follows
    through `opinion_search_signals`)."""
    import datetime
    import hashlib

    from app.legacy_import.opinion_binary import OpinionArchiveBinary
    from app.legacy_import.postipoiss_models import PostipoissLetter, PostipoissLetterFile

    sha = hashlib.sha256(kirja_id.encode()).hexdigest()
    binary = OpinionArchiveBinary.objects.create(
        sha256=sha,
        size_bytes=1024,
        mime_type="application/pdf",
        storage_key=f"opinion-archive/{sha[:2]}/{sha[2:4]}/{sha}",
        source_archive_sha256="a" * 64,
        materialized_at=timezone.now(),
    )
    letter = PostipoissLetter.objects.create(
        kirja_id=kirja_id,
        year=2009,
        register_row=int(kirja_id[-4:]),
        letter_date=datetime.date(2009, 10, 14),
        title=title,
        recipient="Justiitsministeerium",
        body=body,
        package_sha256="b" * 64,
    )
    PostipoissLetterFile.objects.create(
        letter=letter, binary=binary, filename="kiri.pdf", ordinal=1
    )
    return binary


def test_archive_letters_are_found_by_their_text_for_those_who_read_the_archive(
    specialist, administrator
):
    """9.12: «Rein Lang» stood in the salutation of the 2009-2011 letters to the Ministry
    of Justice; neither the archive page nor search_everything could find it."""
    binary = _archive_letter(
        "V2009-0101",
        title="Arvamus võlaõigusseaduse muutmise eelnõule",
        body="Lugupeetud härra Rein Lang. Eesti Kaubandus-Tööstuskoda esitab arvamuse.",
    )

    answer = readers.search_everything(specialist, "Rein Lang")
    rows = [row for row in answer["results"] if row["source_kind"] == "ARCHIVE_LETTER"]
    assert [row["id"] for row in rows] == [str(binary.pk)]
    assert rows[0]["title"] == "Arvamus võlaõigusseaduse muutmise eelnõule"
    assert "Rein Lang" in rows[0]["snippet"] and rows[0]["snippet"].startswith("Saaja:")
    assert rows[0]["source_date"]["date"] == "2009-10-14"
    assert rows[0]["url"].endswith(f"/haldus/arvamuste-arhiiv/{binary.pk}/")

    only = readers.search_everything(specialist, "Rein Lang", kinds=["ARCHIVE_LETTER"])
    assert [row["source_kind"] for row in only["results"]] == ["ARCHIVE_LETTER"]
    assert readers.search_everything(specialist, "Rein Lang", until="2009-01-01")["results"] == []


def test_a_caller_who_may_not_read_the_archive_gets_no_archive_letters(administrator):
    _archive_letter("V2009-0102", title="Arvamus", body="Lugupeetud härra Rein Lang.")
    with pytest.raises(NotFound):
        readers.search_everything(administrator, "Rein Lang", kinds=["ARCHIVE_LETTER"])
