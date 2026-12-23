"""«Tuntud ka kui» — a Teema's popular names (owner KO, 17.12.2026).

«Mootorsõidukimaksu seaduse eelnõu» is what the register calls it; «automaks»
is what everybody types. The names live on `Matter.aliases`, are corrected on
`Muuda teemat` only, are filled in bulk by `import_teema_aliases`, and are
searched like the title.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.core.enums import Visibility
from app.core.errors import DomainError
from app.matters.aliases import ALIAS_TOO_LONG, MAX_ALIASES, TOO_MANY_ALIASES
from app.matters.matter_create_forms import MatterCreateForm
from app.matters.matter_edit_forms import MatterEditForm, edit_initial
from app.matters.matter_edit_services import set_matter_aliases
from app.matters.models import Matter
from app.search.models import SearchDocument, SearchSourceKind
from app.search.services import (
    MATCH_FULLTEXT,
    MATCH_PHRASE,
    TIER_TITLE_PHRASE,
    search_documents,
    search_matters,
)
from tests import factories

pytestmark = pytest.mark.django_db

CAR_TAX = "Mootorsõidukimaksu seaduse eelnõu"
COPYRIGHT = "Autoriõiguse seaduse muutmise seaduse eelnõu"


def _edit_url(matter: Matter) -> str:
    return reverse("matters:matter_edit", kwargs={"pk": matter.pk})


def _form(matter: Matter, aliases: str) -> MatterEditForm:
    return MatterEditForm({"title": matter.title, "aliases": aliases}, matter=matter)


# -- the form --------------------------------------------------------------


def test_the_edit_form_normalises_one_name_per_line(specialist):
    matter = factories.MatterFactory(owner=specialist, title=COPYRIGHT)
    form = _form(
        matter,
        "  erakopeerimise   hüvitis \r\n\r\nTühja kasseti tasu\nERAKOPEERIMISE HÜVITIS\n",
    )
    assert form.is_valid(), form.errors
    assert form.cleaned_data["aliases"] == ["erakopeerimise hüvitis", "Tühja kasseti tasu"]


def test_the_edit_form_refuses_too_many_or_too_long_names(specialist):
    matter = factories.MatterFactory(owner=specialist)
    many = _form(matter, "\n".join(f"nimi {n}" for n in range(MAX_ALIASES + 1)))
    assert not many.is_valid()
    assert many.errors["aliases"] == [TOO_MANY_ALIASES]

    long = _form(matter, "a" * 81)
    assert not long.is_valid()
    assert long.errors["aliases"] == [ALIAS_TOO_LONG]

    exactly = _form(matter, "\n".join(["a" * 80, *(f"n{n}" for n in range(MAX_ALIASES - 1))]))
    assert exactly.is_valid(), exactly.errors


def test_the_field_is_on_muuda_teemat_and_not_on_uus_teema(specialist):
    matter = factories.MatterFactory(owner=specialist, aliases=["automaks"])
    assert "aliases" in MatterEditForm().fields
    assert "aliases" not in MatterCreateForm().fields
    form = MatterEditForm(initial=edit_initial(matter), matter=matter, viewer=specialist)
    assert form["aliases"].value() == "automaks"
    assert "automaks" in str(form["aliases"])


def test_the_edit_page_shows_the_names_under_their_label(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist, aliases=["automaks", "autode maks"])
    page = signed_in.get(_edit_url(matter)).content.decode()
    assert "Tuntud ka kui" in page
    assert "automaks\nautode maks</textarea>" in page


def test_the_edit_page_saves_adds_and_removes_names_with_an_audit_row(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist, title=CAR_TAX, aliases=["vana nimi"])
    response = signed_in.post(
        _edit_url(matter), {"title": CAR_TAX, "aliases": "automaks\nautomaks\n mootorsõidukimaks"}
    )
    assert response.status_code == 302, response.content.decode()[:2000]
    matter.refresh_from_db()
    assert matter.aliases == ["automaks", "mootorsõidukimaks"]
    event = ChangeEvent.objects.get(
        matter=matter, event_type=ChangeEventType.MATTER_ALIASES_CHANGED
    )
    assert event.actor == specialist
    assert event.payload["previous"] == ["vana nimi"]
    assert event.payload["current"] == ["automaks", "mootorsõidukimaks"]


def test_a_post_without_the_box_leaves_the_names_alone(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist, aliases=["automaks"])
    response = signed_in.post(_edit_url(matter), {"title": "Uus pealkiri"})
    assert response.status_code == 302
    matter.refresh_from_db()
    assert matter.title == "Uus pealkiri"
    assert matter.aliases == ["automaks"]


def test_an_empty_box_clears_the_names(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist, aliases=["automaks"])
    signed_in.post(_edit_url(matter), {"title": matter.title, "aliases": ""})
    matter.refresh_from_db()
    assert matter.aliases == []


def test_a_refused_page_says_so_under_the_box(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist)
    response = signed_in.post(_edit_url(matter), {"title": matter.title, "aliases": "a" * 81})
    assert response.status_code == 400
    assert ALIAS_TOO_LONG in response.content.decode()
    matter.refresh_from_db()
    assert matter.aliases == []


def test_the_service_writes_nothing_for_an_unchanged_list_and_refuses_past_the_cap(specialist):
    matter = factories.MatterFactory(owner=specialist, aliases=["automaks"])
    set_matter_aliases(matter=matter, aliases=[" Automaks "], actor=specialist)
    # A case or spacing difference of the same name is a different spelling,
    # which the person chose; the list is what they typed, normalised.
    assert matter.aliases == ["Automaks"]
    events = ChangeEvent.objects.filter(event_type=ChangeEventType.MATTER_ALIASES_CHANGED)
    assert events.count() == 1
    set_matter_aliases(matter=matter, aliases=["Automaks"], actor=specialist)
    assert events.count() == 1
    with pytest.raises(DomainError, match="Kuni 12 nime"):
        set_matter_aliases(matter=matter, aliases=[f"n{n}" for n in range(13)], actor=specialist)


# -- search ----------------------------------------------------------------


def test_an_alias_ranks_like_a_title_ahead_of_a_text_that_mentions_it(specialist):
    mentions = factories.MatterFactory(
        owner=specialist,
        title="Liikluskindlustuse seaduse muutmine",
        brief_summary="Arutelu käigus mainiti ka automaks ja selle mõju.",
    )
    factories.EntryFactory(matter=mentions, body="<p>Automaks tõstab hindu.</p>")
    car_tax = factories.MatterFactory(owner=specialist, title=CAR_TAX, aliases=["automaks"])

    documents = list(search_documents(query="automaks", user=specialist))
    assert documents[0].matter_id == car_tax.pk
    assert documents[0].source_kind == SearchSourceKind.MATTER
    assert int(documents[0].match_tier) == TIER_TITLE_PHRASE

    results = search_matters(query="automaks", user=specialist)
    assert [result.matter for result in results][:2] == [car_tax, mentions]
    assert results[0].match_kind == MATCH_PHRASE
    assert results[1].match_kind == MATCH_FULLTEXT


def test_a_several_word_alias_is_found_as_a_phrase(specialist):
    matter = factories.MatterFactory(
        owner=specialist, title=COPYRIGHT, aliases=["tühja kasseti tasu", "erakopeerimise hüvitis"]
    )
    for query in ("tühja kasseti tasu", "erakopeerimise hüvitis", "tuhja kasseti"):
        found = [result.matter for result in search_matters(query=query, user=specialist)]
        assert found[:1] == [matter], query


def test_saving_new_names_reindexes_the_teema(specialist):
    matter = factories.MatterFactory(owner=specialist, title=CAR_TAX)
    assert search_matters(query="automaks", user=specialist) == []

    set_matter_aliases(matter=matter, aliases=["automaks"], actor=specialist)
    row = SearchDocument.objects.get(matter=matter, source_kind=SearchSourceKind.MATTER)
    assert "automaks" in row.title
    assert [result.matter for result in search_matters(query="automaks", user=specialist)] == [
        matter
    ]

    set_matter_aliases(matter=matter, aliases=[], actor=specialist)
    assert search_matters(query="automaks", user=specialist) == []


def test_an_alias_never_reveals_a_teema_somebody_may_not_see(specialist, reader, administrator):
    hidden = factories.MatterFactory(
        owner=specialist,
        title="Salajane maksueelnõu",
        aliases=["varjatud automaks"],
        visibility=Visibility.RESTRICTED,
    )
    # docs/adr/0181: a READER finds it as the owner does; an outsider never.
    assert [r.matter for r in search_matters(query="varjatud automaks", user=reader)] == [hidden]
    assert search_matters(query="varjatud automaks", user=administrator) == []
    assert not search_documents(query="varjatud automaks", user=administrator).exists()


# -- the import ------------------------------------------------------------


def _csv(tmp_path: Path, body: str, *, bom: bool = False) -> str:
    path = tmp_path / "aliases.csv"
    path.write_bytes(("﻿" if bom else "").encode() + body.encode("utf-8"))
    return str(path)


def test_the_import_is_a_dry_run_by_default(tmp_path, specialist, capsys):
    matter = factories.MatterFactory(owner=specialist, title=CAR_TAX)
    path = _csv(tmp_path, f"matter_id;alias\n{matter.pk};automaks\n", bom=True)
    call_command("import_teema_aliases", path)
    matter.refresh_from_db()
    assert matter.aliases == []
    out = capsys.readouterr().out
    assert "DRY RUN" in out
    assert "+ automaks" in out
    assert not ChangeEvent.objects.filter(
        event_type=ChangeEventType.MATTER_ALIASES_CHANGED
    ).exists()


def test_the_import_merges_audits_reindexes_and_is_idempotent(tmp_path, specialist, capsys):
    car_tax = factories.MatterFactory(owner=specialist, title=CAR_TAX, aliases=["Automaks"])
    copyright_ = factories.MatterFactory(
        owner=specialist, title=COPYRIGHT, reference_year=2023, reference_number=101
    )
    path = _csv(
        tmp_path,
        "matter_id;alias\n"
        f"{car_tax.pk};automaks\n"  # already there, another case
        f"{car_tax.pk};  autode   maks \n"
        "2023_101;tühja kasseti tasu\n"
        "2023_101;erakopeerimise hüvitis\n"
        f"2023_101;{'x' * 81}\n"
        "00000000-0000-0000-0000-000000000000;tundmatu\n",
    )
    call_command("import_teema_aliases", path, "--apply")
    car_tax.refresh_from_db()
    copyright_.refresh_from_db()
    assert car_tax.aliases == ["Automaks", "autode maks"]
    assert copyright_.aliases == ["tühja kasseti tasu", "erakopeerimise hüvitis"]
    out = capsys.readouterr().out
    assert "APPLIED" in out

    events = ChangeEvent.objects.filter(event_type=ChangeEventType.MATTER_ALIASES_CHANGED)
    assert events.count() == 2
    assert all(event.actor is None for event in events)
    assert {event.payload["provenance_source"] for event in events} == {"AI_ALIAS_IMPORT"}

    found = [result.matter for result in search_matters(query="tühja kasseti", user=specialist)]
    assert found[:1] == [copyright_]

    call_command("import_teema_aliases", path, "--apply")
    assert events.count() == 2
    car_tax.refresh_from_db()
    assert car_tax.aliases == ["Automaks", "autode maks"]


def test_the_import_never_removes_and_stops_at_the_cap(tmp_path, specialist):
    held = [f"nimi {n}" for n in range(MAX_ALIASES - 1)]
    matter = factories.MatterFactory(owner=specialist, aliases=held)
    path = _csv(tmp_path, f"matter_id;alias\n{matter.pk};uus üks\n{matter.pk};uus kaks\n")
    call_command("import_teema_aliases", path, "--apply")
    matter.refresh_from_db()
    assert matter.aliases == [*held, "uus üks"]


def test_the_import_refuses_a_file_without_its_header(tmp_path):
    with pytest.raises(CommandError):
        call_command("import_teema_aliases", _csv(tmp_path, "id;name\n1;automaks\n"))


def test_the_import_reindexes_once_however_many_teemad_it_touches(tmp_path, specialist):
    """~600 rows in the real file: one refresh pass, not one per Teema."""
    from unittest import mock

    from app.search import indexing

    matters = [factories.MatterFactory(owner=specialist, title=f"Teema {n}") for n in range(5)]
    names = ["TuMS", "KMS", "MsMS", "AutÕS", "PakS"]
    body = "matter_id;alias\n" + "".join(f"{m.pk};{names[n]}\n" for n, m in enumerate(matters))
    with (
        mock.patch("app.search.signals.refresh_matters") as per_save,
        mock.patch(
            "app.matters.management.commands.import_teema_aliases.refresh_matters",
            wraps=indexing.refresh_matters,
        ) as bulk,
    ):
        call_command("import_teema_aliases", _csv(tmp_path, body), "--apply")
    assert per_save.call_count == 0  # no per-save refresh through the signal
    assert bulk.call_count == 1
    for n, matter in enumerate(matters):
        found = [r.matter for r in search_matters(query=names[n], user=specialist)]
        assert found[:1] == [matter], names[n]
