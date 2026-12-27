"""An opinion found by a word it does not use: the subject words an AI gave it, for «Küsi» and
ChatGPT alone (docs/adr/0247 and 0255, amendments 27.12.2026). Made-up letters only."""

from __future__ import annotations

import json
from typing import Any

import pytest
from django.core.management import CommandError, call_command

from app.ai_helpers import koda_said, subjects
from app.core.enums import Visibility
from app.mcp_server import readers
from app.mcp_server import subjects as naming
from app.search.indexing import rebuild_all
from app.search.services import search
from app.submissions.models import OpinionSubjects
from tests import factories
from tests.test_ai_helper_koda_said import _gate, _on, _sent  # noqa: F401
from tests.test_register_ai_call_characterization import FakeClient, response

pytestmark = pytest.mark.django_db

LETTER = (
    "Koda ei toeta tasu alammäära järsku tõstmist, sest see kasvatab ettevõtjate kulusid. "
    "Pöörduge telefonil +372 5123 4567."
)
PASSAGE = "tasu alammäära järsku tõstmist"
WORD = "miinimumpalk"


def _said(subject: str = WORD, passage: str = PASSAGE) -> dict[str, str]:
    return {"subject": subject, "passage": passage}


def _with_words(*words: str, **matter: Any) -> Any:
    submission = _sent(LETTER, **matter)
    assert subjects.store(submission, [_said(word) for word in words], model="proov")
    return submission


@pytest.fixture(autouse=True)
def _origin(settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"


def _ids(user: Any, query: str, **more: Any) -> list[str]:
    found = readers.search_everything(user, query, **more)
    return [row["id"] for row in found.get("sent_opinions", {}).get("newest", [])]


def test_an_opinion_is_found_by_a_word_it_does_not_use(specialist):
    submission = _with_words(WORD, "elatustase")
    rebuild_all()
    assert _ids(specialist, "miinimumpalga") == [f"sub:{submission.pk}"]
    assert _ids(specialist, "pakendiaktsiis") == []


def test_the_words_are_not_shown_and_the_ordinary_search_is_as_before(specialist):
    _with_words("elatustase")
    rebuild_all()
    assert search(query="elatustase", user=specialist) == []
    found = readers.search_everything(specialist, "elatustase")
    assert found["total"] == 0 and found["sent_opinions"]["total"] == 1
    said = json.dumps(found["sent_opinions"], ensure_ascii=False)
    assert "elatustase" not in said and PASSAGE not in said and "AI gave" in said


def test_a_closed_opinion_is_not_found_by_its_words():
    _with_words("elatustase", visibility=Visibility.RESTRICTED)
    rebuild_all()
    for user in (factories.UserFactory(), factories.DepartmentHeadFactory()):
        assert _ids(user, "elatustase") == []


def test_every_word_of_a_query_is_looked_for(specialist):
    submission = _with_words("väikeettevõtja koormus")
    assert naming.opinions_named(specialist, ["koormus ettevõtja"]) == [submission]
    assert naming.opinions_named(specialist, ["koormus pakend"]) == []


def test_too_many_by_the_ais_words_leaves_those_the_opinion_names(specialist, monkeypatch):
    from app.submissions.models import Submission

    named = _with_words("muu asi")
    Submission.objects.filter(pk=named.pk).update(title="Elatustase Eestis")
    _with_words("elatustase")
    assert len(naming.opinions_named(specialist, ["elatustase"])) == 2
    monkeypatch.setattr(naming, "TOO_COMMON", 1)
    assert naming.opinions_named(specialist, ["elatustase"]) == [named]


@pytest.mark.parametrize(
    "row",
    [
        _said(passage="Koda toetab tõstmist täielikult."),  # not in the letter
        _said(passage="alammäära järsku"),  # too short to be about anything
        _said("üks kaks kolm neli viis kuus"),  # a sentence
        _said("a@b.example"),
        _said(""),
        "miinimumpalk",
        None,
    ],
)
def test_a_subject_without_a_passage_of_the_letter_is_dropped(row):
    assert subjects.checked([row], koda_said.scrub(LETTER)) == []


def test_a_subject_is_kept_once_and_eight_at_most():
    rows = [_said(), _said("Miinimumpalk"), *(_said(f"teema {n}") for n in range(12))]
    kept = [row["subject"] for row in subjects.checked(rows, LETTER)]
    assert kept == [WORD, *(f"teema {n}" for n in range(7))]
    assert subjects.checked("vigane", LETTER) == []


def _run(submission: Any, *rows: Any, quote: str = "") -> FakeClient:
    item = {
        "id": str(submission.pk),
        "line": "Koda ei toeta järsku tõstmist.",
        "quote": quote or LETTER[:80],
        "subjects": list(rows),
    }
    client = FakeClient(lambda request: response(json.dumps({"items": [item]})))
    koda_said.run(_on(), 5, False, client)
    return client


def test_the_nightly_request_gives_the_words_with_the_line():
    submission = _sent(LETTER)
    client = _run(submission, _said(), _said("leiutis", "seda kirjas ei ole kusagil"))
    assert len(client.requests) == 1  # no request of its own
    held = OpinionSubjects.objects.get(submission=submission)
    assert held.words == WORD and held.passages == [_said()]


def test_a_night_without_words_keeps_the_line():
    submission = _sent(LETTER)
    _run(submission)
    submission.refresh_from_db()
    assert submission.summary and not OpinionSubjects.objects.exists()


def _file(tmp_path: Any, opinions: Any, **more: Any) -> Any:
    path = tmp_path / "sonad.json"
    path.write_text(json.dumps({"model": "proov", "opinions": opinions, **more}), "utf-8")
    return path


def test_the_prepared_file_is_checked_again_and_loaded_once(tmp_path, capsys):
    first, held = _sent(LETTER), _with_words("vana sõna")
    closed = _sent(LETTER, visibility=Visibility.RESTRICTED)
    rows = [_said(), _said("leiutis", "seda kirjas ei ole kusagil")]
    path = _file(tmp_path, [{"id": str(s.pk), "subjects": rows} for s in (first, held, closed)])
    call_command("load_opinion_subjects", path, "--dry-run")
    assert OpinionSubjects.objects.count() == 1
    call_command("load_opinion_subjects", path)
    said = capsys.readouterr().out
    assert "failis=3 loetavad=2 lisatud=1 sonu=1 valja_jaetud_sonad=2" in said
    assert WORD not in said
    assert OpinionSubjects.objects.get(submission=first).words == WORD
    assert OpinionSubjects.objects.get(submission=held).words == "vana sõna"
    call_command("load_opinion_subjects", path)
    assert OpinionSubjects.objects.count() == 2


@pytest.mark.parametrize("bad", ["x", [{"id": "x", "subjects": []}], [{"id": "", "subjects": 1}]])
def test_a_bad_file_loads_nothing(tmp_path, bad):
    good = {"id": str(_sent(LETTER).pk), "subjects": [_said()]}
    rows = [good, *bad] if isinstance(bad, list) else bad
    with pytest.raises(CommandError):
        call_command("load_opinion_subjects", _file(tmp_path, rows))
    with pytest.raises(CommandError):
        call_command("load_opinion_subjects", _file(tmp_path, [good, good]))
    with pytest.raises(CommandError):
        call_command("load_opinion_subjects", _file(tmp_path, [good], model=""))
    assert not OpinionSubjects.objects.exists()
