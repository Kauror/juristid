"""The fixed opening of «Majanduspoliitika ülevaade»: the department's action plan.

Every report the board receives opens with the section of the
Poliitikakujundamise ja õigusosakond's action plan **for the report's year**,
then the «Täitmine» table for the period. The text is the department's own,
copied from its reports as written; nothing here is read from a record and
nothing is generated (docs/adr/0199 §4).

**The text stays until the department changes it** (owner, 2.1.2027: «we do the
same work every year … if they change, we will make those changes»). A year
with no `Plan` of its own opens with the latest earlier one, its year changed
in the headings and nothing else touched. When the text does change, a new
`Plan` in `PLANS` holds from its year on, and earlier years keep theirs.

A period before the first registered year, or one across New Year (two years
in one heading), is refused for export with `problem_for`'s sentence; the
draft is kept.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date


@dataclass(frozen=True)
class Plan:
    year: int
    #: The bold lines above the plan table.
    headings: tuple[str, ...]
    #: The plain line introducing the plan table.
    introduction: str
    #: The plan table's first row, spanning both columns.
    table_title: str
    #: ``(label, text)`` rows of the plan table; ``\n`` separates paragraphs.
    rows: tuple[tuple[str, str], ...]


# -- 2026, as in the department's reports ---------------------------------------
_HEADINGS_2026 = (
    "Poliitikakujundamise – ja õigusosakonna tegevuskava 2026",
    "1. valdkond – osalemine poliitikakujundamises",
)
_INTRODUCTION_2026 = "Tegevused ja eesmärgid"
_TABLE_TITLE_2026 = "Tegevuse pealkiri"
_ROWS_2026: tuple[tuple[str, str], ...] = (
    (
        "Tegevuse kirjeldus:",
        "A. Osalemine õigusloomes\n"
        "Eesti ja EL ettevõtlust mõjutavate õigusaktide eelnõude analüüs, arvamuste "
        "koostamine, esitamine asjaomastele institutsioonidele, avalikkusele\n"
        "B. Osalemine strateegiate, poliitikadokumentide, arengukavade väljatöötamisel\n"
        "C. Ettevõtlust mõjutava seadusloome (protsessi) parendamine\n"
        "(riigi survestamine halduskoormuse hindamiseks oluliste teemade puhul; "
        "eelnõude väljatöötamisel mõjude analüüsi läbiviimiseks)\n"
        "D. Koja juhatuse poolt seatud tegevuseesmärkide täitmine.",
    ),
    (
        "Mõju liikmetele /koja tegevusele/ majandusele:",
        "Bürokraatia kasvu vähendamine; bürokraatlike nõuete optimeerimine; liikmete "
        "kulude vähendamine; tingimuste säilitamine või loomine liikmete tulude kasvuks. "
        "/Koja ühiskondliku positsiooni ja mõjujõu kasv / majanduse konkurentsivõime kasv",
    ),
    (
        "Tegevuse olulisus/lisaväärtus:",
        "Kaasaaitamine ettevõtjate konkurentsivõime tugevdamisele / säilitamisele",
    ),
    (
        "Lõpptulemus:",
        "Väärtustub Eesti ühiskonnas ettevõtlus ja majandustegevus, Strateegia valdkond "
        "„Mõju liikmetele“ realiseerub; Koja strateegilised eesmärgid täidetakse",
    ),
    ("Toimumisaeg:", "Pidev tegevus aasta jooksul"),
    (
        "Tegevused:",
        "Eelnõude läbitöötamine, dokumentide, ideekavandite läbitöötamine, analüüs, "
        "liikmetele tutvustamine läbi Koja infokanalite s.h koduleht\n"
        "Liikmete arvamuste küsimine, läbiarutamine\n"
        "Seisukohtade, ettepanekute ja arvamuste edastamine, suhtlus asjaomaste "
        "institutsioonidega",
    ),
    (
        "Partnerid:",
        "Asjaomased ministeeriumid, Riigikogu komisjonid; Valitsus; asjakohased Koja, "
        "liikmed, teised ettevõtlusorganisatsioonid, meediakanalid; EL institutsioonid; "
        "Eurochambres; Euroopa Majandus- ja Sotsiaalkomitee",
    ),
    ("Projektijuht/vastutaja:", "Mait Palts"),
)


#: The plans by the first year they hold for. Add one only when the text changes;
#: write the year in its headings alone, which is where it is carried forward.
PLANS: dict[int, Plan] = {
    2026: Plan(
        year=2026,
        headings=_HEADINGS_2026,
        introduction=_INTRODUCTION_2026,
        table_title=_TABLE_TITLE_2026,
        rows=_ROWS_2026,
    ),
}


def plan_for(start: date, end: date) -> Plan | None:
    """The plan that opens a report for the period; ``None`` when none does."""
    if start.year != end.year:
        return None
    year = start.year
    held = [known for known in PLANS if known <= year]
    if not held:
        return None
    plan = PLANS[max(held)]
    if plan.year == year:
        return plan
    written = re.compile(rf"\b{plan.year}\b")
    return replace(
        plan,
        year=year,
        headings=tuple(written.sub(str(year), heading) for heading in plan.headings),
    )


def problem_for(start: date, end: date) -> str:
    """Why no plan opens this period's report, or ``""`` when one does."""
    if start.year != end.year:
        return (
            "Periood ulatub üle aastavahetuse, aga ülevaade algab ühe aasta tegevuskavaga. "
            "Vali periood ühe aasta piires."
        )
    if plan_for(start, end) is None:
        return (
            f"{start.year}. aasta tegevuskava pole eelnõude töölaual seadistatud, seega selle "
            "perioodi Wordi ülevaadet ei koostata. Valitud teemad ja tekstid jäävad alles."
        )
    return ""
