"""A provision is followed by its wording when a new one shifts the numbers (ADR 0227 §4)."""

from __future__ import annotations

import time

import pytest

from app.riigikogu import outcomes, versions

FIRST = "Ettevõtja esitab aruande registripidajale iga aasta esimeses kvartalis."
SECOND = "Registripidaja avaldab esitatud aruande oma veebilehel kümne päeva jooksul."
THIRD = "Järelevalvet seaduse täitmise üle teostab ministeerium."
NEW = "Trahvi ülemmäär on tuhat eurot."


def _text(*bodies: str) -> str:
    return "\n".join(f"§ {n}. {body}" for n, body in enumerate(bodies, start=1))


def _changes(old: str, new: str) -> list[tuple[str, str]]:
    return [(c.provision, c.kind) for c in versions.compare(old, new).changes]


def test_a_new_section_does_not_rewrite_the_ones_after_it():
    assert _changes(_text(FIRST, SECOND, THIRD), _text(NEW, FIRST, SECOND, THIRD)) == [
        ("§ 1.", "added"),
        ("§ 2.", "moved"),
        ("§ 3.", "moved"),
        ("§ 4.", "moved"),
    ]


def test_a_reworded_section_is_compared_with_itself_under_its_new_number():
    reworded = SECOND.replace("kümne", "viie")
    (added, moved, changed) = versions.compare(
        _text(FIRST, SECOND), _text(NEW, FIRST, reworded)
    ).changes
    assert (added.kind, moved.kind) == ("added", "moved")
    assert (changed.provision, changed.kind, changed.before) == ("§ 3.", "changed", SECOND)


def test_a_deleted_section_is_the_only_one_removed():
    changes = versions.compare(_text(FIRST, SECOND, THIRD), _text(FIRST, THIRD)).changes
    assert [(c.provision, c.kind, c.before) for c in changes] == [
        ("§ 2.", "moved", "§ 3."),
        ("§ 2.", "removed", SECOND),
    ]


def test_a_section_written_anew_under_its_number_is_changed():
    assert _changes(_text(FIRST, SECOND), _text(FIRST, NEW)) == [("§ 2.", "changed")]


@pytest.mark.parametrize(
    ("proposer", "level"),
    [
        ("Eesti Kaubandus- ja Tööstuskoda", "DIRECT"),
        ("Eesti Kaubandus-Tööstuskoda, Eesti Tööandjate Keskliit", "SHARED"),
    ],
)
def test_kodas_name_is_one_proposer(monkeypatch, proposer, level):
    entry = outcomes.evidence.Entry(
        number="1", text="Muuta § 1.", proposer=proposer, decision="FULL", decision_text="Arvestada"
    )
    monkeypatch.setattr(outcomes.evidence, "koda_entries", lambda text: [entry])
    assert outcomes.official("", stage="II")[0]["evidence_level"] == level


def test_very_long_texts_are_paired_by_number(monkeypatch):
    old = "\n".join(f"§ {n}. Säte {n} kehtib ettevõtjale alates aastast" for n in range(1, 6))
    new = old.replace("ettevõtjale", "igale")
    assert {c.kind for c in versions.compare(old, new).changes} == {"changed"}
    shifted = "§ 1. Uus säte\n" + "\n".join(
        f"§ {n + 1}. Säte {n} kehtib igale alates aastast" for n in range(1, 6)
    )
    kinds = [c.kind for c in versions.compare(old, shifted).changes]
    assert kinds == ["added"] + ["changed"] * 5
    monkeypatch.setattr(versions, "_MOST_WORK", 0)
    kinds = [c.kind for c in versions.compare(old, shifted).changes]
    assert kinds == ["changed"] * 5 + ["added"]


def test_three_hundred_long_sections_are_compared_quickly():
    def text(word: str) -> str:
        return "\n".join(
            f"§ {n}. " + " ".join(f"sõna{(n * 31 + k * k) % 997}" for k in range(150)) + f" {word}"
            for n in range(1, 301)
        )

    began = time.perf_counter()
    assert len(versions.compare(text("enne"), text("pärast")).changes) == 300
    assert time.perf_counter() - began < 10
