"""An opinion found by a word it does not use: the subject words an AI gave it, for «Küsi» and
ChatGPT alone (docs/adr/0247 and 0255, amendments 27.12.2026). Made-up letters only."""

from __future__ import annotations

import json
from typing import Any

import pytest
from django.core.management import CommandError, call_command

from app.ai_helpers import koda_said, subjects
from app.ai_helpers.enums import ProposalStatus
from app.ai_helpers.models import OpinionLine
from app.core.enums import Visibility
from app.matters.deletion import permanently_delete_matter, plan_matter_deletion
from app.mcp_server import readers
from app.mcp_server import subjects as naming
from app.register_watch import ai_call
from app.search.indexing import rebuild_all
from app.search.services import search
from app.submissions.models import OpinionSubjects, Submission
from tests import factories
from tests.admin_session import choose, pass_gate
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


def _box(user: Any, query: str) -> list[Any]:
    return [row.submission_id for row in search(query=query, user=user)]


def test_the_search_box_finds_it_without_showing_the_word_or_asking_a_model(
    client, specialist, monkeypatch
):
    submission = _with_words("elatustase")  # no rebuild: storing the words wrote the row
    _with_words("elatustase")  # a second Teema: a lone hit opens its Teema at once
    monkeypatch.setattr(ai_call, "make_client", lambda *a, **k: pytest.fail("a model was asked"))
    assert submission.pk in _box(specialist, "elatustase")
    assert submission.pk in _box(specialist, "elatus")
    result, _ = search(query="elatustase", user=specialist)
    assert "elatustase" not in "".join(run.text for run in result.snippet)
    pass_gate(client)
    choose(client, specialist)
    page = client.get("/otsing/", {"q": "elatustase"}).content.decode()
    assert submission.title in page and page.count("elatustase") == _echoes(client)
    found = readers.search_everything(specialist, "elatustase")
    assert found["sent_opinions"]["total"] == 2
    said = json.dumps([found["results"], found["sent_opinions"]], ensure_ascii=False)
    assert "elatustase" not in said and PASSAGE not in said and "AI gave" in said


def _echoes(client: Any) -> int:
    """How often the page repeats the query itself, counted on one that finds nothing."""
    return client.get("/otsing/", {"q": "leidmatusex"}).content.decode().count("leidmatusex")


def test_the_words_are_looked_up_in_the_index(specialist):
    from django.db import connection

    _with_words("elatustase")
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL enable_seqscan = off")
        cursor.execute(
            "EXPLAIN SELECT 1 FROM search_searchdocument WHERE search_estonian @@ "
            "plainto_tsquery('estonian', 'elatustase')"
        )
        plan = " ".join(row[0] for row in cursor.fetchall())
    assert "Bitmap Index Scan on search_estonian" in plan


def test_the_words_leave_the_index_with_the_letter_and_when_deleted(specialist):
    submission = _with_words("elatustase")
    document = submission.final_version.document
    document.visibility_override = Visibility.RESTRICTED
    document.save()
    assert _box(specialist, "elatustase") == []
    assert naming.opinions_named(specialist, ["elatustase"]) == []
    document.visibility_override = ""
    document.save()
    assert _box(specialist, "elatustase") == [submission.pk]
    submission.final_version = _another_file(submission)
    submission.save()
    assert _box(specialist, "elatustase") == []
    subjects.store(submission, [_said("uus sõna")], model="proov")
    assert _box(specialist, "uus sõna") == [submission.pk]
    OpinionSubjects.objects.get().delete()
    assert _box(specialist, "uus sõna") == []


def test_the_integrity_check_knows_the_words(specialist):
    from app.search.models import SearchDocument

    submission = _with_words("elatustase")
    rebuild_all()
    row = SearchDocument.objects.get(submission=submission)
    assert row.subject_text == "elatustase"
    call_command("check_search_integrity")
    SearchDocument.objects.filter(pk=row.pk).update(subject_text="muu")
    with pytest.raises((CommandError, SystemExit)):
        call_command("check_search_integrity")


def test_a_closed_opinion_is_not_found_by_its_words():
    _with_words("elatustase", visibility=Visibility.RESTRICTED)
    rebuild_all()
    for user in (factories.UserFactory(), factories.DepartmentHeadFactory()):
        assert _ids(user, "elatustase") == []
    # The box shows a «Piiratud» Teema to those who may open it, by these words as by its own.
    asker = factories.UserFactory()
    assert set(_box(asker, "elatustase")) == set(_box(asker, "Arvamus")) - {None}


def test_every_word_of_a_query_is_looked_for(specialist):
    submission = _with_words("väikeettevõtja koormus")
    assert naming.opinions_named(specialist, ["koormus ettevõtja"]) == [submission]
    assert naming.opinions_named(specialist, ["koormus pakend"]) == []


def test_too_many_by_the_ais_words_leaves_those_the_opinion_names(specialist, monkeypatch):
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


def test_an_opinion_answered_before_the_change_is_not_asked_again():
    """What counts is the kept answer, never the prompt or the schema."""
    kept, refused = _sent(LETTER), _sent(LETTER)
    for submission, status in (
        (kept, ProposalStatus.ACCEPTED),
        (refused, ProposalStatus.REJECTED),  # its Kokkuvõte is still empty
    ):
        OpinionLine.objects.create(submission=submission, line="Koda ütles.", status=status)
    client = FakeClient(lambda request: response(json.dumps({"items": []})))
    koda_said.run(_on(), 5, False, client)
    assert client.requests == [] and not OpinionSubjects.objects.exists()


def _cut(submission: Any, written: str, stop: str = "max_tokens") -> FakeClient:
    client = FakeClient(lambda request: response(written, stop=stop))
    koda_said.run(_on(), 5, False, client)
    return client


def _written(submission: Any) -> str:
    item = {
        "id": str(submission.pk),
        "line": 'Koda ei toeta "järsku" tõstmist.',
        "quote": LETTER[:80],
        "subjects": [_said(), _said("teine")],
    }
    return json.dumps({"items": [item]}, ensure_ascii=False)


@pytest.mark.parametrize("left", [1, 12, 60, 120])
def test_an_answer_cut_among_the_words_keeps_the_line(left):
    submission = _sent(LETTER)
    whole = _written(submission)
    assert whole.index('"subjects"') < len(whole) - left
    _cut(submission, whole[:-left])
    submission.refresh_from_db()
    assert submission.summary == OpinionLine.objects.get().line != ""
    assert not OpinionSubjects.objects.exists()
    assert _cut(submission, whole).requests == []  # and is not paid for again


def test_an_answer_cut_before_the_words_or_refused_is_no_answer():
    submission = _sent(LETTER)
    whole = _written(submission)
    _cut(submission, whole[: whole.index('"subjects"') - 20])
    _cut(submission, whole, stop="refusal")
    assert not OpinionLine.objects.exists()


@pytest.mark.parametrize("bad", [None, "x", 5, [None], [{"subject": 1}], [_said("a\x00bc")]])
def test_bad_words_never_cost_the_line(bad):
    submission = _sent(LETTER)
    item = {"id": str(submission.pk), "line": "Koda ei toeta.", "quote": LETTER[:80]}
    answer = json.dumps({"items": [{**item, "subjects": bad}]})
    koda_said.run(_on(), 5, False, FakeClient(lambda request: response(answer)))
    submission.refresh_from_db()
    assert submission.summary and not OpinionSubjects.objects.exists()


def test_words_of_a_letter_since_replaced_find_nothing_and_may_be_replaced(specialist):
    submission, other = _with_words("elatustase"), _sent(LETTER)
    assert not subjects.store(submission, [_said("uus sõna")], model="proov")
    Submission.objects.filter(pk=submission.pk).update(final_version=_another_file(submission))
    submission.refresh_from_db()
    assert naming.opinions_named(specialist, ["elatustase"]) == []
    assert subjects.store(submission, [_said("uus sõna")], model="proov")
    assert naming.opinions_named(specialist, ["elatustase"]) == []
    assert naming.opinions_named(specialist, ["uus sõna"]) == [submission]
    assert not OpinionSubjects.objects.filter(submission=other).exists()


def _another_file(submission: Any) -> Any:
    from app.documents.enums import DocumentRole
    from app.documents.services import add_evidence_version, create_document

    document = create_document(
        matter=submission.matter,
        title="Parandatud",
        role=DocumentRole.KODA_SUBMISSION_FINAL,
        created_by=factories.UserFactory(),
    )
    return add_evidence_version(
        document=document,
        content=b"%PDF-1.4 parandatud",
        original_filename="parandatud.pdf",
        mime_type="application/pdf",
    )


def test_deleting_the_teema_for_good_takes_the_words_and_passages():
    submission = _with_words(WORD)
    head = factories.DepartmentHeadFactory()
    matter = submission.matter
    permanently_delete_matter(
        matter=matter, actor=head, confirmation=plan_matter_deletion(matter).digest
    )
    assert not Submission.objects.filter(pk=submission.pk).exists()
    assert not OpinionSubjects.objects.exists()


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


@pytest.mark.parametrize(
    ("subject", "said", "kept"),
    [
        (WORD, ["miinimumpalga"], ["miinimumpalga"]),
        ("luba", ["loa"], ["loa"]),
        ("sookvoodid", ["sookvoot", "sookvoodi", "sookvoote"], ["sookvoot", "sookvoodi"]),
        ("töötasu alammäär", ["töötasu alammäära"], ["töötasu alammäära"]),
        (WORD, [WORD, "Miinimumpalk", ""], []),
        (WORD, ["alampalga", "miinimumpalga tõus", "miinimum\x00palga"], []),  # another word
        (WORD, "miinimumpalga", []),
        (WORD, [None, 5], []),
        (WORD, None, []),
    ],
)
def test_a_form_is_the_same_words_in_another_case(subject, said, kept):
    assert subjects.forms_of(subject, said) == kept


def test_the_nightly_answer_gives_the_forms_and_a_search_finds_them(specialist):
    submission = _sent(LETTER)
    _run(submission, {**_said(), "forms": ["miinimumpalga", "leiutis"]}, _said("elatustase"))
    held = OpinionSubjects.objects.get()
    assert held.words == "miinimumpalk\nmiinimumpalga\nelatustase"
    assert held.passages == [{**_said(), "forms": ["miinimumpalga"]}, _said("elatustase")]
    assert _box(specialist, "miinimumpalga") == [submission.pk]
    assert _box(specialist, "miinimumpalgad") == [submission.pk]


def _forms(tmp_path: Any, forms: Any) -> Any:
    path = tmp_path / "vormid.json"
    path.write_text(json.dumps({"forms": forms}), "utf-8")
    return path


def test_the_forms_are_added_to_stored_words_and_taken_out_again(specialist, tmp_path, capsys):
    submission, other = _with_words("Miinimumpalk", "elatustase"), _with_words("muu asi")
    before = OpinionSubjects.objects.get(submission=submission).passages
    rebuild_all()  # the integrity check below wants every row, not only these two
    assert _box(specialist, "miinimumpalga") == []
    path = _forms(tmp_path, {WORD: ["miinimumpalga", "leiutis"], "elatustase": []})
    call_command("add_subject_forms", path, "--dry-run")
    assert _box(specialist, "miinimumpalga") == []
    call_command("add_subject_forms", path)
    said = capsys.readouterr().out
    line = "arvamusi=2 muudetud=1 sonu=3 vormidega=1 vorme=1 valja_jaetud_vormid=1"
    assert said.count(line) == 2 and "miinimum" not in said
    assert _box(specialist, "miinimumpalga") == [submission.pk]
    assert _box(specialist, "Miinimumpalk") == [submission.pk]
    call_command("check_search_integrity")
    call_command("add_subject_forms", path)  # a second time changes nothing
    assert "muudetud=0" in capsys.readouterr().out
    call_command("add_subject_forms", "--remove")
    assert _box(specialist, "miinimumpalga") == []
    held = OpinionSubjects.objects.get(submission=submission)
    assert held.words == "Miinimumpalk\nelatustase" and held.passages == before
    assert OpinionSubjects.objects.get(submission=other).words == "muu asi"


@pytest.mark.parametrize("bad", [None, [], {"sõna": "vorm"}, {"sõna": [1]}])
def test_a_bad_list_of_forms_changes_nothing(tmp_path, bad):
    _with_words(WORD)
    with pytest.raises(CommandError):
        call_command("add_subject_forms", _forms(tmp_path, bad))
    with pytest.raises(CommandError):
        call_command("add_subject_forms")
    assert OpinionSubjects.objects.get().words == WORD
