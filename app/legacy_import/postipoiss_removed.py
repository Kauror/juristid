"""Postipoiss letters the owner had deleted because they are not legal work (ADR 0216 §9).

Owner decision 2026-12-09 (KO): «lets delete the 59, we need no clutter»; 72 more on
2026-12-21 (KO): «the non-legal items, 72, let's remove from the database». Kinnituskirjad,
membership certificates and ATA correspondence, grant and project contracts, sponsorship
and business offers, Koda's own administration and representative nominations — none
tied to a Teema. `postipoiss_import remove-list` deletes only numbers listed here, and
`postipoiss.load` never loads them again, so a later top-up package cannot bring them
back. The list lives in code, reviewed like code, rather than in a table: it is a
decision, not data, and it needs no migration.
"""

from __future__ import annotations

REMOVED_KIRJA_IDS: frozenset[str] = frozenset(
    {
        # A teenuskiri (kinnitus, liikmelisus, ATA)
        "V2026-0209",  # Kinnituskiri
        "V2026-0214",  # ATA järelpäring
        "V2026-0216",  # Liikmelisuse tõend eng
        "V2026-row0210",  # Kinnituskiri
        # B projekt/toetusleping (EK, EAS)
        "V2012-0032",  # kaaskiri
        "V2013-0181",  # Signed Agreerment
        "V2013-0235",  # Kordinaatori muutumine
        "V2014-0076",  # Aruanne meetmete rakendamise kohta
        "V2014-0265",  # Costs related to Euresp+ and BEBB projects
        "V2014-0289",  # EEN toetus nähtavuse suurendamise projektile
        "V2015-0068",  # Letter of Undertaking
        "V2017-0022",  # Europe Direct'i teabekeskuse meetmetoetuse erileping
        "V2017-0336",  # Partnerite valik Europe Direct'i teabekeskustena tegutsemiseks Eestis
        "V2018-0032",  # Europe Direct erilepingu kaaskiri
        "V2020-row0037",  # Europe Direct erileping
        "V2021-0060",  # Toetuse Erileping ED/EE/2021-02 ja Partnerluse Raamleping ED/EE/2021-2
        # C koostöö/sponsorlus/äri
        "V2010-0096",  # Koostööettepanek 85. juubeliaastaks
        "V2011-0066",  # Koostööettepanek
        "V2012-0045",  # Ettepanek konverentsi toetamiseks
        "V2012-0055",  # Vastus toetusettepanekule
        "V2012-0072",  # Koostööettepanek Livikole aastaks 2012
        "V2012-0154",  # Äriettepanek
        "V2013-0019",  # Koostööettepanek Livikole 2013
        "V2014-0028",  # Koostööettepanek
        "V2015-0004",  # Koostöö ettepanek Livikole
        "V2015-0036",  # Vastus ettepanekule
        "V2023-0005",  # Ettepanek Usbekistani KTK-le äridelegatsiooni vastuvõtu korraldamiseks
        # D koja enda haldus
        "V2010-0254",  # Kaubamärgi pikendamise taotlus
        "V2011-0279",  # Ettekirjutuse täitmise teade
        "V2011-0298",  # Ettekirjutuse täitmisest
        "V2012-0219",  # hüvitise taotluse lisa
        "V2012-0260",  # gartantiikiri
        "V2013-0200",  # Kaubamärgi pikendamise taotlus (Ametilood)
        "V2014-0233",  # Allkirjastatud mandaatide eksemplarid
        "V2014-0254",  # Omakäeliste allkirjade originaalide edastamine
        "V2015-0087",  # Käsundusleping nõustamisteenuse osutamiseks
        "V2018-0232",  # Kiri parkimisest
        # E esindaja nimetamine
        "REG-PUUDUB-unknown-year-001",  # Esindaja kõrghariduse ja teaduse juhtnõukogus
        "V2009-0015",  # Prioriteetsete suundade juhtkomisjoni liikmete muutmine
        "V2011-0061",  # Elukeskkonna arendamise rakenduskava seirekomisjoni liikmete muutmine
        "V2011-0062",  # Statistikanõukogu liikme muutmine
        "V2011-0101",  # Arengufondi nk liikmetest
        "V2012-0042",  # Esindaja vahetamine Ida-Virumaa Kutsehariduskeskuse nõukogusse
        "V2012-0312",  # Kuuda Pärnumaa Kutsehariduskeskuse nõukogu
        "V2013-0062",  # Esindaja määramine tarbijakaitseseaduse muutmise töörühma
        "V2013-0177",  # Maksejõuetusõiguse ekspertkomisjon
        "V2013-0178",  # Tarbijakaitseseaduse muutmise töörühm
        "V2013-0253",  # Tarbijakaitseseaduse muutmise töörühma liikme vahetamine
        "V2013-0254",  # Elukeskkonna arendamise rakenduskava seirekomisjoni asendusliikme vahe
        "V2013-0275",  # Keskkonnaseadustiku kodifitseerimiskomisjoni liikme muutmine
        "V2014-0033",  # Täiskasvanuhariduse nõukogu liikme vahetamine
        "V2015-0112",  # KredEx nõukogust
        "V2015-0166",  # EMSK liikmetest
        "V2016-0240",  # Tarbijavaidluste komisjoni liikmete nimekirja uue liikme lisamine
        "V2017-0306",  # Tarbijavaidluste komisjoni liikmete nimekirja uue liikme lisamine
        "V2018-0064",  # Tarbijavaidluste komisjoni liikmete nimekirja uue liikme lisamine
        "V2018-0106",  # Tarbijavaidluste komisjoni liikmete nimekirja uue liikme lisamine
        "V2019-0002",  # Tarbijavaidluste komisjoni liikmete nimekirja uue liikme lisamine
        "V2025-0048",  # Euroopa majandus – ja sotsiaalkomitee liikmekandidaatide  nimekirja ar
        # Owner decision 2026-12-21 (KO):
        # «the non-legal items, 72, let's remove from the database».
        # Found by reading all unlinked letters in the 20.12 data audit.
        # No titles here: the repository is public.
        # D koja enda haldus, projektid, toetused, esindajad ja töögrupid
        "V2009-0022",
        "V2009-0029",
        "V2009-0033",
        "V2011-0064",
        "V2011-0171",
        "V2011-0285",
        "V2012-0036",
        "V2012-0097",
        "V2015-0044",
        "V2015-0062",
        "V2015-0190",
        "V2015-0228",
        "V2016-0033",
        "V2018-0070",
        "V2019-0035",
        "V2022-0066",
        "V2022-0139",
        "V2022-0141",
        "V2023-0060",
        "V2024-0136",
        "V2026-0061",
        "REG-PUUDUB-unknown-year-004",
        # E teenuse hinnakiri
        "V2009-0248",
        "V2010-0280",
        # F päring või selgitustaotlus ametile, vastus järelpärimisele
        "V2009-0041",
        "V2010-0102",
        "V2010-0295",
        "V2010-0333",
        "V2012-0089",
        "V2012-0147",
        "V2012-0196",
        "V2012-0226",
        "V2013-0125",
        "V2014-0008",
        "V2015-0090",
        "V2016-0021",
        "V2017-0031",
        "V2017-0043",
        "V2017-0193",
        "V2017-0201",
        "V2019-0266",
        "V2020-row0016",
        "V2020-row0117",
        "V2020-row0147",
        "V2022-0241",
        "V2024-0055",
        # G seisukoht ühe ettevõtte kohtu- või saneerimisasjas
        "V2021-0021",
        "V2021-0085",
        "V2022-0090",
        # H toetuskiri, välispartner, üksikjuhtumi pöördumine
        "V2009-0223",
        "V2010-0143",
        "V2010-0197",
        "V2012-0153",
        "V2014-0258",
        "V2014-0278",
        "V2015-0082",
        "V2015-0165",
        "V2015-0214",
        "V2016-0175",
        "V2017-0118",
        "V2019-0023",
        "V2019-0154",
        "V2019-0278",
        "V2020-row0266",
        "V2021-0171",
        "V2022-0091",
        "V2023-0126",
        "V2023-0129",
        # I meeldetuletus või tähtaja pikendamise palve
        "V2014-0306",
        "V2019-0156",
        "V2024-0078",
        "V2025-0108",
    }
)
