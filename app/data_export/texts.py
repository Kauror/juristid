"""The export's own words, for the person who unpacks it and the one who loads it."""

from __future__ import annotations

HOW_TO = """Juristidi eksport ZIP-failidena

1. Laadi kõik ZIP-failid ühte kausta. Üksikust osast ei piisa.
2. Paki iga ZIP lahti samasse kausta. Windowsis: paremklõps failil, «Paki kõik välja»,
   ja vali iga faili puhul sama sihtkaust, näiteks C:\\Juristid.
   Vali lühike sihtkaust: väga pikki failiteid Windows lahti ei paki.
3. Sihtkausta tekib kaust «juristid». Ava seal Juristid.xlsx või index.html.

Allalaaditud faili avab Excel kaitstud vaates. Vajuta seal «Luba redigeerimine» (Enable
Editing). Kui Excel küsib lingi avamisel kinnitust, siis kinnita: link avab faili sellestsamast
kaustast.

Kui tahad kontrollida, kas allalaadimine õnnestus: failis kontrollsummad.txt on iga
ZIP-faili SHA-256. Windowsis annab sama arvu PowerShelli käsk Get-FileHash.
"""

DELETED_TEEMAD = """Jäädavalt kustutatud teemasid ekspordis ei ole. Tabelites on neist alles
ainult read, millele teised read viitavad, ilma tekstita. Kustutatud teema real on
«deleted_at» täidetud."""

FORMAT = (
    """Ekspordi vorming, versioon 1

Kõik tekstifailid on UTF-8. Kellaajad on ISO 8601 kujul koos ajavööndiga, kuupäevad kujul
AAAA-KK-PP. CSV eraldaja on semikoolon. Tühi väärtus on JSON-is null.

andmed/<tabel>.jsonl
  Üks tabel failis, üks rida real, iga rida on JSON-objekt. Veerg «id» on rea võti (kahel
  loenduritabelil «year»). Teise tabeli reale viitab veerg, mille nimi lõpeb «_id».
andmed/kirjeldus.json
  Iga tabeli ja veeru nimetus, tüüp, kas väärtus võib puududa, millisele tabelile veerg
  viitab («viitab») ja mida koodid tähendavad («vaartused»).
andmed/versioon.json
  Millise Juristidi versiooni tabelid need on.
failid.csv
  Iga faili kohta rida: «tee» on faili asukoht ekspordis, «kirje» ja «kirje_id» on tabel
  ja rida, mille fail see on, «sha256» on sisu kontrollsumma. Sama sisu võib olla mitme
  kirje fail; siis on neil sama «tee».

Kõige tähtsamad tabelid
  matters.Matter                 teema
  matters.Entry                  sissekanne; matter_id
  submissions.Submission         koja arvamus; matter_id
  submissions.SubmissionRecipient arvamuse saaja; submission_id, organisation_id
  documents.Document             teema dokument; matter_id
  documents.DocumentVersion      dokumendi fail; document_id; fail ise failid.csv kaudu
  documents.DocumentLink         millise kirje juurde dokument kuulub
  organisations.Organisation     asutused
  legacy_import.PostipoissLetter kiri; teemaga seob legacy_import.PostipoissPairing
  legacy_import.LegacySourcePage OneNote'i leht; teemaga seob legacy_import.MatterSourcePage
  accounts.User                  inimeste nimed, millele viitavad «owner_id», «author_id» jt

Eemaldatud kirjetel on «removed_at» täidetud. Laadija otsustab, kas võtab need kaasa.

"""
    + DELETED_TEEMAD
    + """

teema.json iga teema kaustas on sama sisu teema kaupa kokku pandult, koos nimedega
(«<veerg>_nimi»). Laadimiseks piisab kaustast «andmed» ja failist failid.csv.

Laadimine tühja Juristidi: manage.py load_export --from <kaust juristid>
"""
)
