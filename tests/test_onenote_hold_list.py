# ruff: noqa: F811
"""A reviewed list of held OneNote items decided as one act (owner decision 11.12).

Invented captures and Teemad only, from the held-items world of
``test_ls2_c_onenote_holds``: one shared file on Teemad A and B, one empty
file held on C.
"""

from __future__ import annotations

import pytest
from django.core.management import CommandError, call_command

from app.documents.models import Document
from app.legacy_import import onenote_coverage as cov
from app.legacy_import.management.commands import onenote_hold_list as cmd
from app.legacy_import.onenote_coverage_models import OneNoteHoldDecision
from tests.test_ls2_c_onenote_holds import _item, people, world  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db

REASON = "Plokk 1: lehe kuupäev ja faili sisu ühtivad"


def _write(tmp_path, lines):
    path = tmp_path / "list.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


def _run(path, people, *extra):
    call_command(
        "onenote_hold_list",
        "--list",
        path,
        "--actor",
        people["admin"].upn,
        "--viewer",
        people["reader"].upn,
        *extra,
    )


def test_a_listed_shared_file_goes_on_the_named_teema_only(world, people, tmp_path):
    shared = _item("shared:", people["reader"])
    ref = cmd._reference(next(t for t in shared.teemad if t.matter_id == str(world["b"].pk)))
    world["settings"].REAL_DATA_ALLOWED = True
    _run(_write(tmp_path, [f"{shared.key};ASSOCIATE;{ref};{REASON}"]), people)
    assert Document.objects.filter(matter=world["b"]).count() == 1
    assert not Document.objects.filter(matter=world["a"]).exists()
    decision = OneNoteHoldDecision.objects.get(item_key=shared.key)
    assert decision.final and decision.reason == REASON and decision.actor == people["admin"]


def test_dry_run_and_a_misfit_line_write_nothing(world, people, tmp_path):
    shared = _item("shared:", people["reader"])
    empty = _item("import:", people["reader"])
    world["settings"].REAL_DATA_ALLOWED = True
    good = f"{shared.key};ASSOCIATE;{cmd._reference(shared.teemad[0])};{REASON}"
    _run(_write(tmp_path, [good]), people, "--dry-run")
    assert not OneNoteHoldDecision.objects.exists()
    # A Teema that is not one of the file's candidates stops the whole list.
    with pytest.raises(CommandError, match="ei ole ootel"):
        _run(_write(tmp_path, [good, f"{shared.key}x;ASSOCIATE;1999_1;{REASON}"]), people)
    with pytest.raises(CommandError, match="pole selle faili valikus"):
        _run(_write(tmp_path, [f"{shared.key};ASSOCIATE;1999_1;{REASON}"]), people)
    # A copy whose bytes are nowhere else in Juristid is never rejected.
    with pytest.raises(CommandError, match="samu baite pole"):
        _run(_write(tmp_path, [good, f"{empty.key};REJECT;;{REASON}"]), people)
    assert (
        not OneNoteHoldDecision.objects.exists()
        and not Document.objects.filter(matter__in=[world["a"], world["b"]]).exists()
    )


def test_a_shared_file_is_not_rejected_by_a_list(world, people, tmp_path):
    shared = _item("shared:", people["reader"])
    with pytest.raises(CommandError, match="jagatud faili"):
        _run(_write(tmp_path, [f"{shared.key};REJECT;;{REASON}"]), people)


def test_a_copy_whose_bytes_are_on_a_document_is_rejected(world, people, tmp_path, monkeypatch):
    empty = _item("import:", people["reader"])
    monkeypatch.setattr(cmd, "_bytes_on_a_document", lambda sha: True)
    world["settings"].REAL_DATA_ALLOWED = True
    _run(_write(tmp_path, [f"{empty.key};REJECT;;Täpne koopia, samad baidid teemal"]), people)
    assert OneNoteHoldDecision.objects.get(item_key=empty.key).final
    assert cov.held_counts()  # still readable


def test_the_list_format_and_the_expected_count_are_checked(world, people, tmp_path):
    with pytest.raises(CommandError, match="kujul"):
        _run(_write(tmp_path, ["shared:x;ASSOCIATE;2026_1"]), people)
    with pytest.raises(CommandError, match="mitu korda"):
        _run(_write(tmp_path, [f"k;REJECT;;{REASON}", f"k;REJECT;;{REASON}"]), people)
    with pytest.raises(CommandError, match="oodati 2"):
        _run(_write(tmp_path, [f"k;REJECT;;{REASON}"]), people, "--expect", "2")


def test_writing_needs_real_data_allowed(world, people, tmp_path):
    shared = _item("shared:", people["reader"])
    world["settings"].REAL_DATA_ALLOWED = False
    line = f"{shared.key};ASSOCIATE;{cmd._reference(shared.teemad[0])};{REASON}"
    with pytest.raises(CommandError, match="REAL_DATA_ALLOWED"):
        _run(_write(tmp_path, [line]), people)


def test_all_puts_a_shared_file_on_every_teema_of_its_page(world, people, tmp_path):
    from app.legacy_import.source_pages import LegacySourceResourceImport, ResourceImportState

    shared = _item("shared:", people["reader"])
    world["settings"].REAL_DATA_ALLOWED = True
    _run(_write(tmp_path, [f"{shared.key};ASSOCIATE;ALL;{REASON}"]), people)
    for name in ("a", "b"):
        documents = Document.objects.filter(matter=world[name])
        assert documents.count() == 1
        assert documents.get().current_version.sha256 == shared.resource.sha256
    rows = LegacySourceResourceImport.objects.filter(pk__in=[t.row.pk for t in shared.teemad])
    assert {r.state for r in rows} == {ResourceImportState.IMPORTED}
    assert all(r.document_id for r in rows)
    decision = OneNoteHoldDecision.objects.get(item_key=shared.key)
    assert decision.final and decision.reason == REASON
    with pytest.raises(cov.HoldNotFound):
        cov.held_item(shared.key, viewer=people["reader"])


def test_all_is_only_for_an_associate_of_a_shared_file(world, people):
    empty = _item("import:", people["reader"])
    with pytest.raises(cov.HoldDecisionRefused):
        cov.decide_hold(
            empty.key,
            actor=people["admin"],
            viewer=people["reader"],
            decision="REJECT",
            reason=REASON,
            token=cov.item_token(empty),
            all_teemad=True,
        )
    assert not OneNoteHoldDecision.objects.filter(final=True).exists()
