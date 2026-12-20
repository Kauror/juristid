"""Arhiivikirjad → one letter: what the page says about a Postipoiss letter.

Every archive letter in production is a Postipoiss letter with no archive
occurrence and no extracted text (9.12). Before this the page showed a title, a
hash and a link form: no Kirja ID, no words of the letter, nothing suggesting
where it belongs, and «Sisu ei ole veel loetud» for letters whose text
Postipoiss had read all along (KO 9.12).
"""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from app.core.enums import Visibility
from app.legacy_import.opinion_binary import OpinionArchiveBinary
from app.legacy_import.opinion_search import rebuild_archive_index
from app.legacy_import.postipoiss_models import (
    PairingState,
    PairingTier,
    PostipoissLetter,
    PostipoissLetterFile,
    PostipoissPairing,
)
from app.matters.models import Matter
from tests import factories
from tests.test_opinion_archive_search import held, hold  # noqa: F401 - the shared corpus

pytestmark = pytest.mark.django_db

LETTER_TEXT = (
    "Rahandusministeerium Meie 30.07.2021 nr 4/162 Arvamuse esitamine "
    "käibemaksuseaduse muutmise seaduse eelnõu kohta. Lugupeetud minister. "
) + "Koda leiab, et eelnõu vajab täiendamist. " * 40


def _postipoiss_letter(
    *, sha: str, body: str = LETTER_TEXT, suggested=None, tier=PairingTier.B
) -> OpinionArchiveBinary:
    """A Postipoiss letter as production holds it: a binary, no occurrence."""
    binary = OpinionArchiveBinary.objects.create(
        sha256=sha,
        size_bytes=2048,
        mime_type="application/pdf",
        storage_key=f"opinion-archive/{sha[:2]}/{sha[2:4]}/{sha}",
        source_archive_sha256="p" * 64,
        materialized_at=timezone.now(),
    )
    letter = PostipoissLetter.objects.create(
        kirja_id="V2021-0162",
        year=2021,
        register_row=162,
        registered_on=datetime.date(2021, 7, 30),
        letter_date=datetime.date(2021, 7, 30),
        title="Käibemaksuseaduse muutmise seaduse eelnõu",
        recipient="Rahandusministeerium",
        department="Poliitikakujundamise- ja õigusosakond",
        body=body,
        package_sha256="0" * 64,
    )
    PostipoissLetterFile.objects.create(letter=letter, binary=binary, filename="kiri.pdf")
    PostipoissPairing.objects.create(
        letter=letter, tier=tier, suggested_matter=suggested, state=PairingState.PENDING
    )
    rebuild_archive_index(force=True)
    return binary


def _detail(client, user, binary) -> str:
    client.force_login(user)
    response = client.get(reverse("legacy_import:opinion_archive_detail", kwargs={"pk": binary.pk}))
    assert response.status_code == 200
    return response.content.decode()


def test_the_page_shows_the_letters_own_facts(client, reader):
    page = _detail(client, reader, _postipoiss_letter(sha="e" * 64))

    assert "V2021-0162" in page
    assert "Rahandusministeerium" in page
    assert "30.07.2021" in page
    assert "Poliitikakujundamise- ja õigusosakond" in page


def test_the_postipoiss_text_is_shown_instead_of_not_read(client, reader):
    page = _detail(client, reader, _postipoiss_letter(sha="e" * 64))

    assert "Sisu ei ole veel loetud" not in page
    assert "Arvamuse esitamine käibemaksuseaduse muutmise seaduse eelnõu kohta" in page
    assert "Näita kogu teksti" in page


def test_a_letter_without_text_says_where_to_read_it(client, reader):
    page = _detail(client, reader, _postipoiss_letter(sha="e" * 64, body=""))

    assert "teksti ei ole eelnõude töölauale loetud" in page
    assert "Näita kogu teksti" not in page


def test_an_empty_occurrence_table_is_not_drawn(client, reader):
    page = _detail(client, reader, _postipoiss_letter(sha="e" * 64))

    assert "Esinemised arhiivis" not in page


def test_occurrences_are_still_listed_where_they_exist(client, reader, held):  # noqa: F811
    first, _ = held
    page = _detail(client, reader, first)

    assert "Esinemised arhiivis" in page
    assert "Opinions/2024/esimene.pdf" in page


def test_the_postipoiss_proposal_is_suggested(client, reader):
    teema = factories.MatterFactory(title="Käibemaksu ettepanekute teema")
    page = _detail(client, reader, _postipoiss_letter(sha="e" * 64, suggested=teema))

    assert "Soovitatud teemad" in page
    assert "Käibemaksu ettepanekute teema" in page
    assert "Postipoisi võrdlus pakkus" in page


def test_a_restricted_proposal_is_named_to_a_business_reader(client, reader):
    """A READER reads RESTRICTED Teemad (docs/adr/0181), here as everywhere."""
    restricted = factories.MatterFactory(
        title="Piiratud käibemaksu teema", visibility=Visibility.RESTRICTED
    )
    page = _detail(client, reader, _postipoiss_letter(sha="e" * 64, suggested=restricted))

    assert "Piiratud käibemaksu teema" in page


def test_a_proposal_the_reader_may_not_open_is_not_named(client, reader):
    """A tombstoned Teema is outside `visible_to`; the FK still reaches it."""
    hidden = factories.MatterFactory(title="Kustutatud käibemaksu teema")
    Matter.objects.filter(pk=hidden.pk).update(deleted_at=timezone.now())
    page = _detail(client, reader, _postipoiss_letter(sha="e" * 64, suggested=hidden))

    assert "Kustutatud käibemaksu teema" not in page
    assert str(hidden.pk) not in page


def test_the_reference_field_has_no_value_like_placeholder(client, reader):
    """`2025_44` read as a prefilled reference on the live page (9.12)."""
    page = _detail(client, reader, _postipoiss_letter(sha="e" * 64))

    assert 'placeholder="2025_44"' not in page


# -- the layout (UI cleanup item 14, KO 16.12.2026) ---------------------------


def test_the_facts_are_in_a_rail_after_the_main_column(client, reader):
    """The Teema page's shape: content and topics first, the letter's facts in
    a rail that comes last in the DOM, so a narrow screen keeps the order."""
    page = _detail(client, reader, _postipoiss_letter(sha="e" * 64))

    main = page.index('class="archletter__main"')
    rail = page.index('class="archletter__rail"')
    assert main < rail
    facts = page[rail:]
    for fact in ("Saaja", "Postipoisi kiri", "Postipoisi sidumine", "Fail", "V2021-0162"):
        assert fact in facts
    assert ">Ava kiri</a>" in facts
    assert 'aria-label="Laadi alla"' in facts


def test_the_facts_leave_out_the_hash_and_the_repeated_date(client, reader):
    page = _detail(client, reader, _postipoiss_letter(sha="e" * 64))

    assert "SHA-256" not in page
    assert "e" * 16 not in page
    rail = page[page.index('class="archletter__rail"') :]
    assert "<dt>Kuupäev</dt>" not in rail
    assert ">Laadi alla</a>" not in page


def test_the_text_has_no_provenance_line(client, reader):
    page = _detail(client, reader, _postipoiss_letter(sha="e" * 64))

    assert "Tekst Postipoisist" not in page
    assert "Tekst arhiivi tekstituvastusest" not in page


def test_main_column_order_is_text_then_linked_then_suggested(client, reader):
    teema = factories.MatterFactory(title="Käibemaksu ettepanekute teema")
    page = _detail(client, reader, _postipoiss_letter(sha="e" * 64, suggested=teema))

    sisu = page.index('id="kirja-sisu"')
    seotud = page.index('id="seotud-teemad"')
    soovitatud = page.index('id="soovitatud-teemad"')
    assert sisu < seotud < soovitatud < page.index('class="archletter__rail"')


def _reading(fragments, *, locator="SECTION") -> str:
    """A Teema document's reading of some bytes; returns their SHA-256."""
    from app.documents.derivatives import DocumentDerivative, DocumentTextFragment
    from app.documents.enums import DerivativeStatus

    version = factories.send_opinion_through_services(
        factories.MatterFactory(), factories.UserFactory()
    ).final_version
    derivative = DocumentDerivative.objects.create(
        version=version,
        kind="EXTRACTED_TEXT",
        generator="test",
        generator_version="1",
        status=DerivativeStatus.ACTIVE,
    )
    for ordinal, text in enumerate(fragments, start=1):
        DocumentTextFragment.objects.create(
            derivative=derivative, ordinal=ordinal, text=text, locator_kind=locator
        )
    return str(version.sha256)


def test_the_text_keeps_the_paragraphs_of_a_reading_of_the_same_bytes(client, reader):
    sha = _reading(
        [
            "Rahandusministeerium\nMeie 30.07.2021 nr 4/162",
            "Lugupeetud minister\n" + "Koda leiab, et eelnõu vajab täiendamist. " * 30,
        ]
    )
    binary = _postipoiss_letter(sha=sha, body="RahandusministeeriumMeie 30.07.2021 nr 4/162")

    page = _detail(client, reader, binary)

    assert "<p>Rahandusministeerium</p>" in page
    assert "<p>Meie 30.07.2021 nr 4/162</p>" in page
    assert "<p>Lugupeetud minister</p>" in page
    assert "RahandusministeeriumMeie" not in page


def test_a_pdf_reading_is_rejoined_into_paragraphs(client, reader):
    from app.legacy_import.letter_paragraphs import _pages_as_paragraphs

    page = (
        "Eesti Kaubandus-Tööstuskoda tänab võimaluse eest avaldada arvamust ning\n"
        "esitab järgnevalt oma märkused ja ettepanekud seoses eelnõuga, mis on\n"
        "esitatud kooskõlastamiseks.\n"
        "Lugupeetud minister\n"
        "Kohustuste tagasiulatuv mõju on meie hinnangul vastuolus õiguskindlusega."
    )

    assert _pages_as_paragraphs([page]) == [
        "Eesti Kaubandus-Tööstuskoda tänab võimaluse eest avaldada arvamust ning "
        "esitab järgnevalt oma märkused ja ettepanekud seoses eelnõuga, mis on "
        "esitatud kooskõlastamiseks.",
        "Lugupeetud minister",
        "Kohustuste tagasiulatuv mõju on meie hinnangul vastuolus õiguskindlusega.",
    ]


def test_without_a_reading_the_postipoiss_text_is_one_paragraph(client, reader):
    page = _detail(client, reader, _postipoiss_letter(sha="e" * 64))

    assert page.count('<div class="archiveletter__text"><p>') == 1
