"""Koda under its own name only: `organisation.is_koda_label` (ADR 0264, amendment 19.12.2026).

Where a document attributes a comment or an amendment to an organisation, another chamber
of commerce is another organisation, whether it is called «Kaubanduskoda» or
«Kaubandus-Tööstuskoda». The lenient `names_koda`, which other readers rely on, is
unchanged.
"""

from __future__ import annotations

import pytest

from app.riigikogu import organisation

OWN = (
    "Eesti Kaubandus-Tööstuskoda",
    "Eesti Kaubandus- ja Tööstuskoda",
    "Eesti Kaubandus- Tööstuskoda",
    "Kaubandus-Tööstuskoda",
    "Eesti Kaubanduskoda",
    "Kaubanduskoda",
    "EKTK",
    "MTÜ Eesti Kaubandus-Tööstuskoda",
    "Eesti Tööandjate Keskliit, Eesti Kaubandus-Tööstuskoda",
    "Ministeerium arutas eelnõu Eesti Kaubandus-Tööstuskojaga.",
    "Arvestatud. Eesti Kaubandus-Tööstuskoda nõustub.",
)
OTHERS = (
    "Ameerika Kaubanduskoda Eestis",
    "Saksa-Balti Kaubanduskoda",
    "Rootsi Kaubanduskoda Eestis",
    "Soome-Eesti Kaubanduskoda",
    "Briti-Eesti Kaubanduskoda",
    "Rahvusvaheline Kaubanduskoda",
    "Rahvusvaheline Kaubanduskoda (ICC Eesti)",
    "Eesti Põllumajandus-Kaubanduskoda",
    "Ukraina Kaubandus-Tööstuskoda",
    "Eesti-Vene Kaubandus-Tööstuskoda",
    "Soome-Eesti Kaubandus-Tööstuskoda",
    "Ameerika Kaubandus-Tööstuskoda Eestis",
)


@pytest.mark.parametrize("label", OWN)
def test_kodas_own_names_are_koda(label: str) -> None:
    assert organisation.is_koda_label(label)


@pytest.mark.parametrize("label", OTHERS)
def test_another_chamber_of_commerce_is_not_koda(label: str) -> None:
    assert not organisation.is_koda_label(label)


def test_the_lenient_reading_is_unchanged() -> None:
    assert organisation.names_koda("Ukraina Kaubandus-Tööstuskoda")
    assert not organisation.names_koda("Kaubanduskoda")
    assert not organisation.names_koda("Eesti Põllumajandus-Kaubanduskoda")
    assert organisation.koda_parties("Ukraina Kaubandus-Tööstuskoda; Riigikantselei") == [
        "Ukraina Kaubandus-Tööstuskoda"
    ]


def test_a_proposer_line_is_split_between_organisations_only() -> None:
    assert organisation.proposers(
        "Eesti Kaubandus- ja Tööstuskoda ja Eesti Tööandjate Keskliit; Majanduskomisjon, "
        "Ameerika Kaubanduskoda Eestis ning Eesti Pangaliit"
    ) == [
        "Eesti Kaubandus- ja Tööstuskoda",
        "Eesti Tööandjate Keskliit",
        "Majanduskomisjon",
        "Ameerika Kaubanduskoda Eestis",
        "Eesti Pangaliit",
    ]
    assert organisation.proposers("") == []


def test_stripping_kodas_name_leaves_another_chambers() -> None:
    rest = organisation.strip_koda("Ameerika Kaubanduskoda Eestis, Eesti Kaubandus-Tööstuskoda")
    assert "Ameerika Kaubanduskoda Eestis" in rest and "Tööstuskoda" not in rest
    assert organisation.strip_koda("Eesti Kaubandus- ja Tööstuskoda").strip() == ""
    assert organisation.strip_koda("Ukraina Kaubandus-Tööstuskoda") == (
        "Ukraina Kaubandus-Tööstuskoda"
    )
