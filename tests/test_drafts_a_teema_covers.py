"""A draft a Teema already covers leaves «Uued eelnõud», only on a certain match
(ADR 0218, amendment 2026-12-28). Synthetic drafts and Teemad."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

import pytest
from django.test import Client, override_settings
from django.urls import reverse

from app.core.enums import Visibility
from app.matters.enums import MatterDataClass
from app.matters.models import Matter, MatterProceduralLink
from app.register_watch import already_teema, candidates
from app.register_watch.models import (
    CandidateItem,
    CandidateStatus,
    TargetOrigin,
    TopicCandidate,
    WatchTarget,
)
from app.register_watch.models import WatchSource as S
from app.workflow.enums import Disposition
from tests import factories

pytestmark = pytest.mark.django_db

DAY = dt.date(2026, 12, 2)
BILL = "11111111-2222-4333-8444-555555555555"
LIST = "register_watch:candidates"


def _draft(title: str, *papers: tuple[Any, ...], day: dt.date = DAY) -> TopicCandidate:
    """A waiting draft; each paper is ``(source, detail)`` or ``(source, detail, title)``."""
    draft = TopicCandidate.objects.create(title=title, match_key=candidates.match_key(title))
    for number, (source, detail, *named) in enumerate(papers or ((S.ADR_MKM, ""),)):
        bill = source == S.RIIGIKOGU
        CandidateItem.objects.create(
            candidate=draft,
            source=source,
            external_id=f"draft:{BILL}" if bill else f"{draft.pk}:{number}",
            title=named[0] if named else title,
            occurred_on=day,
            url=f"https://adr.rik.ee/mkm/dokument/{str(draft.pk)[:8]}{number}",
            detail=detail,
        )
    return draft


def _teema(title: str, received: dt.date | None = DAY, **extra: Any) -> Matter:
    return factories.MatterFactory(title=title, received_date=received, **extra)


def _status(draft: TopicCandidate) -> str:
    draft.refresh_from_db()
    return draft.status


# -- the rule ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("draft", "teema"),
    [
        # Endings, covering words, spaces and quotes do not make another name.
        (
            "Näidismääruse eelnõu",
            "Näidismääruse eelnõu",
        ),
        (
            "Näidisisiku väärteokaristuste korrastamise väljatöötamiskavatsuse kooskõlastamine",
            "Näidisisiku väärteokaristuste korrastamine",
        ),
        (
            'Muinsuskaitseameti arvamus määruse "nõuded näidisprojektile" eelnõule',
            'Taristuministri määrus "Nõuded näidisprojektile"',
        ),
        (
            "Majandus- ja tööstusministri määruse „Näidisettevõtete programmi toetus“ eelnõu",
            "Näidisettevõtete programmi toetus",
        ),
        (
            "Vabariigi Valitsuse määruse „Riiginäidisplaani nõuded“ eelnõu kooskõlastamine",
            "Vabariigi Valitsuse määruse „Riigi näidisplaani nõuded“ eelnõu",
        ),
        (
            "Näidisseaduse muutmise seaduse väljatöötamiskavatsuse (teenistuse korralduse"
            " ajakohastamine) kooskõlastamiseks esitamine",
            "Näidisseaduse muutmise seaduse väljatöötamiskavatsus (teenistuse korralduse"
            " ajakohastamine)",
        ),
    ],
)
def test_the_same_full_name_close_in_time_is_the_same_draft(draft, teema):
    assert already_teema.same_name(draft, teema)


@pytest.mark.parametrize(
    ("draft", "teema"),
    [
        # Many drafts amend one law under one name: the name alone never decides.
        ("Näidisseaduse muutmise seaduse eelnõu", "Näidisseaduse muutmise seaduse eelnõu"),
        (
            "Näidisseaduse muutmise seaduse eelnõu (lõivude tõstmine)",
            "Näidisseaduse muutmise seaduse eelnõu (töötajate koondamine)",
        ),
        (
            "Näidisseaduse muutmise seaduse eelnõu",
            "Näidisseaduse muutmise seaduse eelnõu (töötajate koondamine)",
        ),
        # The quoted name is the amended regulation's, not the draft's.
        (
            "Määruse nr 86 „Näidisseadmete loetelu ja hinnad“ muutmine",
            "Näidisseadmete loetelu ja hinnad",
        ),
        ("Näidistasu alammäära kehtestamine", "Näidistasu alammäär 2027. aastaks"),
        # A title that names nothing matches nothing.
        ("Eelnõu kooskõlastamine", "Arvamus eelnõu kohta"),
    ],
)
def test_a_name_that_leaves_doubt_is_not(draft, teema):
    assert not already_teema.same_name(draft, teema)


def test_the_same_number_takes_the_draft_off_whatever_the_dates():
    draft = _draft("Näidisseaduse muutmise seadus (1122 SE)", (S.RIIGIKOGU, "1122 SE"))
    teema = _teema("Näidisseaduse muutmise seaduse eelnõu (1122 SE)", received=None)

    assert already_teema.reconcile() == (1, 0)

    assert _status(draft) == CandidateStatus.ATTACHED
    assert draft.matter == teema
    assert draft.decided_by is None
    assert draft.auto_match["basis"] == already_teema.NUMBER


def test_another_number_is_another_draft():
    _teema("Liiklusnäidise muutmise seaduse eelnõu (teemaks lõivud) 986 SE")
    draft = _draft("Liiklusnäidise muutmise seaduse eelnõu (teemaks lõivud) (1066 SE)")

    assert already_teema.reconcile() == (0, 0)
    assert _status(draft) == CandidateStatus.NEW


def test_a_numbered_draft_is_never_matched_by_its_name():
    _teema("Näidismääruse eelnõu")
    draft = _draft("Näidismääruse eelnõu (1115 SE)")

    already_teema.reconcile()

    assert _status(draft) == CandidateStatus.NEW


@pytest.mark.parametrize(
    ("active", "status"), [(True, CandidateStatus.ATTACHED), (False, CandidateStatus.NEW)]
)
def test_a_bill_already_tied_to_the_teema(active, status):
    teema = _teema("Hoopis teise nimega teema", received=None)
    WatchTarget.objects.create(
        matter=teema,
        source=S.RIIGIKOGU,
        identifier=BILL,
        origin=TargetOrigin.LINKED,
        active=active,
    )
    draft = _draft("Näidisseaduse muutmise seadus (1108 SE)", (S.RIIGIKOGU, "1108 SE"))

    already_teema.reconcile()

    assert _status(draft) == status


@pytest.mark.parametrize(
    ("apart", "status"), [(30, CandidateStatus.ATTACHED), (31, CandidateStatus.NEW)]
)
def test_a_name_counts_only_within_thirty_days(apart, status):
    _teema("Näidismääruse eelnõu", received=DAY - dt.timedelta(days=apart))
    draft = _draft("Näidismääruse eelnõu")

    already_teema.reconcile()

    assert _status(draft) == status


@pytest.mark.parametrize(
    "extra",
    [
        {
            "is_open": False,
            "disposition": Disposition.COMPLETED,
            "closed_at": dt.datetime(2026, 12, 3, tzinfo=dt.UTC),
        },
        {"visibility": Visibility.RESTRICTED},
        {"data_class": MatterDataClass.TEST},
        {"received_date": None},
    ],
)
def test_only_an_open_ordinary_teema_with_a_date_covers_a_draft_by_name(extra):
    teema = _teema("Näidismääruse eelnõu")
    Matter.objects.filter(pk=teema.pk).update(**extra)
    draft = _draft("Näidismääruse eelnõu")

    already_teema.reconcile()

    assert _status(draft) == CandidateStatus.NEW


def test_two_teemad_that_fit_leave_the_draft_alone():
    first = _teema("Näidismääruse eelnõu")
    _teema("Näidismääruse eelnõu")
    draft = _draft("Näidismääruse eelnõu")

    already_teema.reconcile()
    assert _status(draft) == CandidateStatus.NEW
    # Nor when only one of them is asked about.
    assert already_teema.certain_matches([draft], [first]) == []


def test_the_models_suggestion_is_no_match():
    teema = _teema("Hoopis teise nimega teema")
    draft = _draft("Näidismääruse eelnõu")
    TopicCandidate.objects.filter(pk=draft.pk).update(related_matter=teema)

    already_teema.reconcile()

    assert _status(draft) == CandidateStatus.NEW


# -- what is written ---------------------------------------------------------------


@override_settings(RIIGIKOGU_MONITORING=True)
def test_the_teema_gets_the_links_and_the_bill_and_nothing_else():
    teema = _teema("Näidisseaduse muutmise seaduse eelnõu (1122 SE)")
    before = Matter.objects.values().get(pk=teema.pk)
    draft = _draft(
        "Näidisseaduse muutmise seadus (1122 SE)",
        (S.RIIGIKOGU, "1122 SE"),
        *[(S.ADR_MKM, f"2-3/{n} · Sissetulev kiri · Kaitseministeerium") for n in range(6)],
    )

    already_teema.reconcile()

    links = teema.procedural_links.all()
    assert len(links) == candidates.MAX_LINKS
    assert all(link.label.endswith("· lisatud automaatselt") for link in links)
    [tie] = WatchTarget.objects.filter(matter=teema)
    assert (tie.identifier, tie.origin, tie.linked_by) == (BILL, TargetOrigin.LINKED, None)
    after = Matter.objects.values().get(pk=teema.pk)
    changed = {key for key in before if before[key] != after[key]} - {"updated_at"}
    assert changed == set()
    assert not teema.source_organisations.exists()
    assert _status(draft) == CandidateStatus.ATTACHED


@override_settings(RIIGIKOGU_MONITORING=True)
def test_what_a_person_took_off_the_teema_stays_off(department_head):
    from app.matters.removal import remove_matter_record

    teema = _teema("Näidisseaduse muutmise seaduse eelnõu (1122 SE)")
    draft = _draft("Näidisseaduse muutmise seadus (1122 SE)", (S.RIIGIKOGU, "1122 SE"))
    link = MatterProceduralLink.objects.create(
        matter=teema, kind="RIIGIKOGU", url=draft.items.get().url
    )
    remove_matter_record(
        matter_id=teema.pk, kind_key="menetluslink", record_id=link.pk, actor=department_head
    )
    WatchTarget.objects.create(
        matter=teema,
        source=S.RIIGIKOGU,
        identifier=BILL,
        origin=TargetOrigin.LINKED,
        active=False,
    )

    already_teema.reconcile()

    assert _status(draft) == CandidateStatus.ATTACHED
    assert not teema.procedural_links.filter(removed_at__isnull=True).exists()
    assert not WatchTarget.objects.get(matter=teema).active


def test_one_failure_leaves_the_other_drafts_done(monkeypatch):
    _teema("Esimese näidismääruse eelnõu")
    _teema("Teise näidismääruse eelnõu")
    broken = _draft("Esimese näidismääruse eelnõu")
    fine = _draft("Teise näidismääruse eelnõu")
    write = already_teema._write_links

    def fails_once(candidate, matter):
        if candidate.pk == broken.pk:
            raise RuntimeError("katki")
        return write(candidate, matter)

    monkeypatch.setattr(already_teema, "_write_links", fails_once)

    assert already_teema.reconcile() == (1, 1)
    assert _status(broken) == CandidateStatus.NEW
    assert _status(fine) == CandidateStatus.ATTACHED


def test_a_deleted_teema_gives_the_draft_back():
    teema = _teema("Näidismääruse eelnõu")
    draft = _draft("Näidismääruse eelnõu")
    already_teema.reconcile()
    Matter.objects.filter(pk=teema.pk).update(deleted_at=dt.datetime(2026, 12, 5, tzinfo=dt.UTC))

    already_teema.reconcile()

    assert _status(draft) == CandidateStatus.NEW
    assert draft.matter is None


@override_settings(REGISTER_SWEEP=True)
def test_the_nightly_sweep_does_it_before_the_model_and_the_bell(monkeypatch, department_head):
    from app.register_watch.models import CandidateNotice

    monkeypatch.setattr(candidates, "_sources", lambda since: iter(()))
    _teema("Näidismääruse eelnõu")
    draft = _draft("Näidismääruse eelnõu")

    run = candidates.sweep(use_ai=False, today=DAY)

    assert run.errors == []
    assert _status(draft) == CandidateStatus.ATTACHED
    assert not CandidateNotice.objects.exists()


# -- «Uus teema» -------------------------------------------------------------------


def _signed_in(user: Any) -> Client:
    client = Client()
    client.force_login(user)
    return client


def _file(user: Any, title: str, **answers: Any) -> Matter:
    client = _signed_in(user)
    address = reverse("matters:matter_create")
    page = client.get(address).content.decode()
    token = re.search(r'name="intake" value="([^"]+)"', page).group(1)
    saved = client.post(
        address, {"title": title, "owner": str(user.pk), "intake": token, **answers}
    )
    assert saved.status_code == 302
    return Matter.objects.get(title=title)


ROUND = (
    (S.ADR_SOM, "1.2-3/1 · Sissetulev kiri · Kaitseministeerium"),
    (S.ADR_RAM, "1.1-11/2 · Sissetulev kiri · Kaitseministeerium"),
)


def test_a_teema_a_lawyer_files_takes_its_draft_and_gets_the_sender(specialist):
    sender = factories.OrganisationFactory(name="Kaitseministeerium")
    draft = _draft("Näidismääruse eelnõu", *ROUND)

    teema = _file(specialist, "Näidismääruse eelnõu", received_date="03.12.2026")

    assert _status(draft) == CandidateStatus.ATTACHED
    assert draft.matter == teema
    assert list(teema.source_organisations.all()) == [sender]
    assert teema.procedural_links.count() == 2
    assert teema.received_date == dt.date(2026, 12, 3)


def test_a_matching_that_fails_never_stops_the_teema_from_being_saved(specialist, monkeypatch):
    draft = _draft("Näidismääruse eelnõu", *ROUND)

    def fails(*_args):
        raise RuntimeError("katki")

    monkeypatch.setattr(already_teema, "_write_links", fails)

    assert _file(specialist, "Näidismääruse eelnõu").pk
    assert _status(draft) == CandidateStatus.NEW


def test_a_filed_teema_beside_another_that_fits_takes_nothing(specialist):
    _teema("Näidismääruse eelnõu")
    draft = _draft("Näidismääruse eelnõu", *ROUND)
    filed = factories.MatterFactory(title="Näidismääruse eelnõu", received_date=DAY)

    assert already_teema.match_new_teema(filed, actor=specialist) == 0
    assert _status(draft) == CandidateStatus.NEW


def test_a_sender_the_lawyer_named_stays(specialist):
    factories.OrganisationFactory(name="Kaitseministeerium")
    named = factories.OrganisationFactory(name="Näidisamet")
    _draft("Näidismääruse eelnõu", *ROUND)

    teema = _file(
        specialist,
        "Näidismääruse eelnõu",
        received_date="03.12.2026",
        source_organisations=[str(named.pk)],
    )

    assert list(teema.source_organisations.all()) == [named]


@pytest.mark.parametrize(
    ("papers", "sender"),
    [
        (ROUND, "Kaitseministeerium"),
        (((S.RIIGIKOGU, "1122 SE"),), "Riigikogu"),
        # The register is the letter's receiver, not its sender.
        (((S.HTM_REGISTER, "8-3/26/1 · Kliimaministeerium"),), ""),
        (((S.ADR_JDM, "8-2/1 · Väljaminev kiri · Kliimaministeerium"),), ""),
        ((*ROUND, (S.ADR_JDM, "8-2/1 · Sissetulev kiri · Rahandusministeerium")), ""),
        (((S.ADR_MKM, "2-2/1 · Sissetulev kiri · Eesti Näidisliit"),), ""),
        (
            ((S.ADR_MKM, "2-2/1 · Sissetulev kiri · Kaitseministeerium", "Arvamus eelnõu kohta"),),
            "",
        ),
    ],
)
def test_the_sender_is_named_only_when_the_letters_agree(papers, sender):
    assert candidates.sender_name(_draft("Näidismääruse eelnõu", *papers)) == sender


# -- «Too tagasi» ------------------------------------------------------------------


@override_settings(RIIGIKOGU_MONITORING=True)
def test_bringing_it_back_undoes_the_match_for_good(department_head):
    teema = _teema("Näidisseaduse muutmise seaduse eelnõu (1122 SE)")
    own = MatterProceduralLink.objects.create(
        matter=teema, kind="OTHER", url="https://www.riigikogu.ee/oma"
    )
    draft = _draft("Näidisseaduse muutmise seadus (1122 SE)", (S.RIIGIKOGU, "1122 SE"))
    already_teema.reconcile()
    client = _signed_in(department_head)
    page = client.get(reverse(LIST)).content.decode()
    assert "Juba teemana olemas (1)" in page
    assert reverse("matters:matter_detail", kwargs={"pk": teema.pk}) in page

    client.post(
        reverse("register_watch:candidate_decide", kwargs={"pk": draft.pk}), {"otsus": "tagasi"}
    )

    assert _status(draft) == CandidateStatus.NEW
    assert draft.kept_apart_by == department_head
    assert list(teema.procedural_links.filter(removed_at__isnull=True)) == [own]
    assert not WatchTarget.objects.filter(matter=teema, active=True).exists()
    already_teema.reconcile()
    assert _status(draft) == CandidateStatus.NEW
    assert "Juba teemana olemas" not in client.get(reverse(LIST)).content.decode()


def test_only_what_the_rule_took_off_can_be_brought_back(department_head, specialist):
    teema = _teema("Hoopis teise nimega teema")
    seo = candidates.attach(_draft("Näidismääruse eelnõu"), teema, actor=department_head)
    address = reverse("register_watch:candidate_decide", kwargs={"pk": seo.pk})

    _signed_in(department_head).post(address, {"otsus": "tagasi"})
    assert _status(seo) == CandidateStatus.ATTACHED

    # Not the head: the page is not theirs.
    assert _signed_in(specialist).post(address, {"otsus": "tagasi"}).status_code == 404
