"""Several drafts amending one act are several «Uued eelnõud» rows (ADR 0218, 2026-12-26)."""

from __future__ import annotations

import datetime as dt

import pytest
from django.test import override_settings

from app.register_watch import candidates
from app.register_watch.models import CandidateItem, CandidateStatus, Strength, TopicCandidate
from app.register_watch.models import WatchSource as S
from app.register_watch.sources.items import Item

pytestmark = pytest.mark.django_db

DAY = dt.date(2026, 11, 20)
NAME = "Näidisseadustiku muutmise seaduse eelnõu"


def _seen(
    title: str,
    *,
    after: int = 0,
    source: S = S.ADR_MKM,
    detail: str = "",
) -> TopicCandidate:
    """The register shows a document ``after`` days from `DAY`; the candidate it stands on."""
    key = f"{source}:{CandidateItem.objects.count()}"
    day = DAY + dt.timedelta(days=after)
    candidates.store(
        source,
        [Item(key, title, day, detail=detail)],
        since=day - dt.timedelta(days=4),
        marks=set(),
    )
    return CandidateItem.objects.get(external_id=key).candidate


def _decided(candidate: TopicCandidate, user, status: str = CandidateStatus.DISMISSED) -> None:
    candidates._decide(candidate, status, user, None)


@pytest.mark.parametrize("status", [CandidateStatus.DISMISSED, CandidateStatus.ADDED])
def test_a_later_draft_on_the_same_act_is_its_own_row(status, department_head):
    first = _seen(NAME)
    _decided(first, department_head, status)

    later = _seen(NAME, after=120)

    assert later != first
    assert later in candidates.worth_telling()


@pytest.mark.parametrize("strength", [Strength.WEAK, Strength.NONE])
def test_a_later_draft_does_not_disappear_under_a_folded_one(strength):
    first = _seen(NAME)
    TopicCandidate.objects.filter(pk=first.pk).update(strength=strength)

    assert _seen(NAME, after=120) in candidates.worth_telling()


def test_two_bills_on_one_act_are_two_rows(department_head):
    first = _seen("Näidisseadustiku muutmise seadus (1100 SE)", source=S.RIIGIKOGU)
    _decided(first, department_head)

    second = _seen("Näidisseadustiku muutmise seadus (1101 SE)", source=S.RIIGIKOGU, after=3)

    assert second != first
    assert second.status == CandidateStatus.NEW
    # A ministry's letter goes to the bill it names.
    assert _seen(f"Arvamus: {NAME} (1100 SE)", after=90) == first


def test_a_name_that_goes_further_is_not_filed_under_a_decided_row(department_head):
    first = _seen(NAME)
    _decided(first, department_head)

    wider = _seen("Näidisseadustiku ja pakendiseaduse muutmise seaduse eelnõu", after=5)

    assert wider != first


@pytest.mark.parametrize("status", [CandidateStatus.NEW, CandidateStatus.DISMISSED])
def test_the_same_draft_in_two_registers_is_one_row(status, department_head):
    first = _seen(f"{NAME} kooskõlastamiseks esitamine")
    if status != CandidateStatus.NEW:
        _decided(first, department_head, status)

    assert _seen(f"{NAME} kooskõlastamine", source=S.ADR_RAM, after=2) == first
    assert _seen("Arvamus näidisseadustiku muutmise seaduse eelnõule", after=40) == first
    # Each letter carries the round on.
    assert _seen(f"{NAME} kooskõlastamine märkustega", source=S.ADR_JDM, after=75) == first
    first.refresh_from_db()
    assert first.status == status


@pytest.mark.parametrize(
    ("title", "detail"),
    [
        (f"{NAME} uuesti kooskõlastamiseks esitamine", ""),
        (f"Täiendatud {NAME[0].lower()}{NAME[1:]}", ""),
        (NAME, "8-1/5465-7 · Väljaminev kiri"),
    ],
)
def test_a_later_version_of_a_decided_draft_is_not_new(title, detail, department_head):
    first = _seen(NAME, detail="8-1/5465-1 · Väljaminev kiri")
    _decided(first, department_head)

    assert _seen(title, after=150, detail=detail) == first
    assert not candidates.worth_telling().exists()


def test_a_draft_that_reaches_the_riigikogu_stays_one_row(department_head):
    first = _seen(NAME)
    _decided(first, department_head)

    bill = _seen("Näidisseadustiku muutmise seadus (1100 SE)", source=S.RIIGIKOGU, after=150)

    assert bill == first
    assert bill.status == CandidateStatus.NEW
    assert bill.reopened_at is not None


@override_settings(REGISTER_SWEEP=True)
def test_a_folded_draft_is_judged_again_when_it_reaches_the_riigikogu():
    first = _seen(NAME)
    TopicCandidate.objects.filter(pk=first.pk).update(strength=Strength.WEAK, reason="Vähe seotud.")

    bill = _seen("Näidisseadustiku muutmise seadus (1100 SE)", source=S.RIIGIKOGU, after=60)

    assert bill == first
    assert (bill.strength, bill.reason) == (Strength.UNJUDGED, "")
    assert bill in candidates.worth_telling()


@pytest.mark.parametrize("status", [CandidateStatus.DISMISSED, CandidateStatus.ADDED])
@pytest.mark.parametrize("source", [S.ADR_MKM, S.RIIGIKOGU])
def test_a_paper_without_a_date_is_not_filed_by_its_name_alone(status, source, department_head):
    first = _seen(NAME, detail="8-1/5465-1")
    undated = Item("x", f"{NAME} uuesti", None, detail="8-1/77-1")
    key = candidates.match_key(NAME)
    assert candidates._candidate_for(source, undated, key) == first  # still on the list

    _decided(first, department_head, status)
    assert candidates._candidate_for(source, undated, key) is None
    same_case = Item("y", NAME, None, detail="8-1/5465-2")
    assert candidates._candidate_for(S.ADR_MKM, same_case, key) == first


@pytest.mark.parametrize("strength", [Strength.WEAK, Strength.NONE])
def test_a_paper_without_a_date_does_not_join_a_folded_row(strength):
    first = _seen(NAME)
    TopicCandidate.objects.filter(pk=first.pk).update(strength=strength)
    undated = Item("x", NAME, None)
    assert candidates._candidate_for(S.ADR_RAM, undated, candidates.match_key(NAME)) is None
