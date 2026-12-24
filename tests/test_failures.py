"""The failure list (docs/adr/0279): what is recorded, what never is, and that recording
costs the page nothing, whatever breaks."""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
from typing import Any

import pytest
from django.core.management import call_command
from django.db import OperationalError, ProgrammingError
from django.http import HttpRequest, HttpResponse
from django.test import Client, override_settings
from django.urls import path, reverse
from django.utils import timezone

from app.accounts.enums import UserRole
from app.core import failures
from app.core.management.commands import nightly_maintenance
from app.core.models import FailureReason, RecordedFailure
from app.haldus import failures_views
from app.register_watch import ai_call, register_files
from app.register_watch.sources.http import DeadlineExceeded, FetchError
from app.riigikogu import analysis
from tests import factories
from tests.admin_session import apply_admin_gate, choose, full_admin, technical_admin, verified
from tests.failures_fixture import failure, seed
from tests.test_ai_helper_past_positions import _on, _pair
from tests.test_ai_helpers_button import _press
from tests.test_ai_helpers_button import web as web

pytestmark = pytest.mark.django_db

#: What an error or a form might quote; it may reach no row, file or line.
QUOTED = "sk-secret Mari Maasikas"


def _breaks(request: HttpRequest) -> HttpResponse:
    raise ValueError(QUOTED)


def _database(request: HttpRequest) -> HttpResponse:
    raise OperationalError(QUOTED)


def _refuses(request: HttpRequest) -> HttpResponse:
    return HttpResponse("Täida see väli", status=400)


def _notes(request: HttpRequest) -> HttpResponse:
    try:
        raise FetchError(QUOTED, status=503)
    except FetchError as error:
        failures.note(error=error, service="register")
        try:
            raise RuntimeError("wrapped") from error
        except RuntimeError as outer:
            failures.note(error=outer)
    return HttpResponse("saved")


def _fine(request: HttpRequest) -> HttpResponse:
    return HttpResponse("ok")


urlpatterns = [
    path("breaks/", _breaks, name="breaks"),
    path("database/", _database, name="database"),
    path("refuses/", _refuses, name="refuses"),
    path("notes/", _notes, name="notes"),
    path("fine/", _fine, name="fine"),
]


def handler404(request: HttpRequest, exception: Exception) -> HttpResponse:
    return HttpResponse(status=404)


@pytest.fixture
def site(tmp_path, settings):
    """A site of small views behind the recorder alone."""
    settings.FAILURE_SPOOL_DIR = str(tmp_path)
    failures._last_retry = 0.0
    with override_settings(
        ROOT_URLCONF="tests.test_failures",
        MIDDLEWARE=["app.core.failures.FailureMiddleware"],
    ):
        yield Client(raise_request_exception=False)


# -- what is recorded -------------------------------------------------------------


def test_an_unhandled_error_is_one_row_without_its_message_or_the_form(site, settings):
    settings.APPLICATION_REVISION = "abc1234567"
    answer = site.post(f"/breaks/?q={QUOTED}", {"nimi": QUOTED})

    assert answer.status_code == 500
    row = RecordedFailure.objects.get()
    assert (row.route, row.method, row.reason) == ("breaks", "POST", FailureReason.PROGRAM)
    assert (row.error_type, row.count, row.release) == ("ValueError", 1, "abc1234567")
    everything = " ".join(str(value) for value in RecordedFailure.objects.values_list().get())
    assert "secret" not in everything and "Maasikas" not in everything


def test_a_repeated_failure_is_the_same_row_with_a_count(site):
    for _ in range(4):
        site.get("/breaks/")
    assert RecordedFailure.objects.get().count == 4


def test_an_ordinary_refusal_a_missing_page_and_a_good_answer_leave_nothing(site):
    assert [site.get(f"/{one}/").status_code for one in ("refuses", "missing", "fine")] == [
        400,
        404,
        200,
    ]
    assert not RecordedFailure.objects.exists()


def test_a_noted_failure_raised_on_is_still_one(site):
    assert site.post("/notes/").content == b"saved"
    row = RecordedFailure.objects.get()
    assert (row.service, row.status, row.reason) == ("register", 503, FailureReason.SERVICE_ERROR)


def test_outside_a_request_nothing_is_recorded():
    failures.note(error=ValueError(QUOTED))
    failures.about("not an id")
    assert not RecordedFailure.objects.exists()


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (type("NoModelKey", (Exception,), {})(), FailureReason.NO_KEY),
        (type("OutboundClosed", (Exception,), {})(), FailureReason.CLOSED),
        (type("APITimeoutError", (Exception,), {})(), FailureReason.TIMEOUT),
        (DeadlineExceeded("x"), FailureReason.TIMEOUT),
        (type("AuthenticationError", (Exception,), {"status_code": 401})(), FailureReason.REFUSED),
        (type("RateLimitError", (Exception,), {"status_code": 429})(), FailureReason.BUSY),
        (type("OverloadedError", (Exception,), {"status_code": 529})(), FailureReason.BUSY),
        (FetchError("x", status=500), FailureReason.SERVICE_ERROR),
        (FetchError("x"), FailureReason.NO_ANSWER),
        (ConnectionRefusedError(), FailureReason.NO_ANSWER),
        (OperationalError(), FailureReason.DATABASE),
        (KeyError("x"), FailureReason.PROGRAM),
        (None, FailureReason.OTHER),
    ],
)
def test_the_reason_comes_from_the_class_and_the_status(error, reason):
    assert failures.reason_for(error) == reason


# -- it never costs the page anything -----------------------------------------------


@pytest.mark.parametrize("broken", ["_describe", "store", "_spool", "_retry_spool"])
def test_a_broken_recorder_changes_no_answer(site, monkeypatch, broken):
    def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError(QUOTED)

    monkeypatch.setattr(failures, broken, fail)
    if broken == "_spool":
        monkeypatch.setattr(failures, "store", fail)
    assert site.get("/breaks/").status_code == 500
    assert site.post("/notes/").content == b"saved"
    assert site.get("/fine/").content == b"ok"


def test_a_database_failure_waits_in_the_file_and_is_stored_later(site, tmp_path):
    assert site.get("/database/").status_code == 500
    waiting = tmp_path / "juristid-failures.jsonl"
    assert not RecordedFailure.objects.exists()
    assert "secret" not in waiting.read_text(encoding="utf-8")
    assert json.loads(waiting.read_text(encoding="utf-8"))["reason"] == "DATABASE"

    assert site.get("/fine/").content == b"ok"
    row = RecordedFailure.objects.get()
    assert (row.reason, row.error_type) == (FailureReason.DATABASE, "OperationalError")
    assert list(tmp_path.iterdir()) == []


def test_the_waiting_file_has_a_ceiling_and_a_broken_line_is_skipped(
    site, tmp_path, monkeypatch, caplog
):
    monkeypatch.setattr(failures, "SPOOL_MAX_BYTES", 10)
    site.get("/database/")
    site.get("/database/")
    waiting = tmp_path / "juristid-failures.jsonl"
    assert _lines(tmp_path) == 1
    assert "failure log: the waiting file is full, 1 not stored" in caplog.text
    with waiting.open("a", encoding="utf-8") as handle:
        handle.write('not json\n{"unknown": 1}\n')
    site.get("/fine/")
    assert RecordedFailure.objects.count() == 1


def _lines(tmp_path) -> int:
    waiting = tmp_path / "juristid-failures.jsonl"
    return len(waiting.read_text(encoding="utf-8").splitlines()) if waiting.exists() else 0


def test_what_the_table_refuses_is_dropped_with_one_warning(site, tmp_path, monkeypatch, caplog):
    """A missing right or a refused value: trying again would be refused again."""
    real = failures.store

    def refuse(found: list[failures.Failure]) -> None:
        if found[0].route == "breaks":
            raise ProgrammingError(QUOTED)
        real(found)

    monkeypatch.setattr(failures, "store", refuse)
    site.get("/breaks/")
    failures._store_or_spool([failure(route="breaks"), failure()])
    assert _lines(tmp_path) == 0
    assert RecordedFailure.objects.get().route == "haldus:ai_helpers_run"  # the other one stays
    warnings = [r.getMessage() for r in caplog.records if r.name == "app.core.failures"]
    assert warnings == ["failure log: storing failed: ProgrammingError"] * 2
    caplog.clear()
    site.get("/fine/")
    assert not [r for r in caplog.records if r.name == "app.core.failures"]


def test_a_database_that_stays_away_keeps_the_line_for_a_day_only(
    site, tmp_path, monkeypatch, caplog
):
    def away(found: list[failures.Failure]) -> None:
        raise OperationalError(QUOTED)

    monkeypatch.setattr(failures, "store", away)
    monkeypatch.setattr(failures, "SPOOL_RETRY_SECONDS", 0.0)
    old = timezone.now() - failures.SPOOL_MAX_AGE - dt.timedelta(minutes=1)
    failures._spool([failure(), failure(at=old.isoformat())])
    site.get("/fine/")
    assert _lines(tmp_path) == 1
    site.get("/fine/")
    assert _lines(tmp_path) == 1
    warnings = [r.getMessage() for r in caplog.records if r.name == "app.core.failures"]
    assert warnings == ["failure log: 1 waiting too long or unreadable, not stored"]


def test_a_day_has_a_ceiling_first_without_the_teema_then_none(monkeypatch):
    monkeypatch.setattr(failures, "ROWS_PER_DAY", 2)
    ids = [f"00000000-0000-4000-8000-00000000000{n}" for n in range(5)]
    for one in ids:
        failures.store([failure(matter_id=one)])
    # two with their Teema, then one row for all the others
    assert sorted(RecordedFailure.objects.values_list("count", flat=True)) == [1, 1, 3]
    for n in range(4):
        failures.store([failure(route=f"r{n}")])
    assert RecordedFailure.objects.count() == 4


def test_one_request_leaves_a_bounded_number(site, monkeypatch):
    monkeypatch.setattr(failures, "PER_REQUEST", 1)
    monkeypatch.setattr(failures, "_chain", lambda error: [error])
    site.post("/notes/")
    assert RecordedFailure.objects.count() == 1


# -- the presses --------------------------------------------------------------------


@pytest.fixture
def noted(rf):
    """What a press recorded, read without the rest of the request."""
    token = failures._current.set(failures._Request(rf.post("/haldus/")))
    current = failures._current.get()
    assert current is not None
    yield current.found
    failures._current.reset(token)


class _Answer:
    def __init__(self, stop: str, text: str) -> None:
        self.stop_reason = stop
        self.usage = None
        self.content = [type("Block", (), {"type": "text", "text": text})()]


class _Client:
    """A model client whose one request answers with ``said`` or raises it."""

    def __init__(self, said: Any) -> None:
        self.said = said
        self.beta = self
        self.messages = self

    def create(self, **kwargs: Any) -> Any:
        if isinstance(self.said, Exception):
            raise type(self.said)(*self.said.args)  # its own error each time
        return self.said


@pytest.mark.parametrize(
    ("said", "reason"),
    [
        (ConnectionError(QUOTED), "NO_ANSWER"),
        (_Answer("max_tokens", ""), "INCOMPLETE"),
        (_Answer("end_turn", "not json"), "UNREADABLE"),
    ],
)
def test_every_failed_model_request_is_noted_once(noted, monkeypatch, said, reason):
    answer = ai_call.call_items(
        setting="AI_HELPERS_MODEL",
        system="s",
        prompt=lambda: "p",
        schema={},
        max_tokens=1,
        timeout=1.0,
        key=lambda row: 1,
        usage=ai_call.Usage(),
        client=_Client(said),
        service="ai_helper_valdkond",
    )
    assert isinstance(answer, ai_call.Failure)
    monkeypatch.setattr(ai_call, "make_client", lambda *args: _Client(said))
    with pytest.raises((ConnectionError, RuntimeError, ValueError)):
        analysis.AnthropicModel(service="ai_helper_bill_changes", authorised=True).answer(
            system="s", prompt="p", schema={}
        )
    assert [(one.service, one.reason) for one in noted] == [
        ("ai_helper_valdkond", reason),
        ("ai_helper_bill_changes", reason),
    ]


def test_a_press_without_the_model_key_is_one_entry_and_one_line(noted, monkeypatch, caplog):
    monkeypatch.setattr(ai_call.outbound, "require_open", lambda *args: None)
    monkeypatch.setattr(ai_call.model_key, "model_key", lambda: "")

    @contextlib.contextmanager
    def helper() -> Any:
        """What a helper does with it: the failure is caught, wrapped and noted again."""
        try:
            yield
        except Exception as error:
            failures.note(error=error)

    with ai_call.by_button(), helper():
        analysis.AnthropicModel(service="ai_helper_bill_changes", authorised=True).answer(
            system="s", prompt="p", schema={}
        )
    assert [(one.reason, one.error_type, one.service) for one in noted] == [
        ("NO_KEY", "NoModelKey", "ai_helper_bill_changes")
    ]
    assert len([r for r in caplog.records if r.levelname == "ERROR"]) == 1


def test_a_real_press_that_fails_is_one_row_with_its_teema(client, specialist, web, tmp_path):
    web.STATS_CHAT_KEY_FILE = str(tmp_path / "missing.env")
    current, _earlier = _pair(specialist)
    _on()
    _press(client, specialist, current)
    row = RecordedFailure.objects.get()
    assert (row.reason, row.service, row.count) == ("NO_KEY", "ai_helper_past_positions", 1)
    assert (row.matter_id, row.role) == (current.pk, specialist.role)


def test_a_register_that_does_not_answer_is_noted_with_its_teema(noted, monkeypatch):
    matter = factories.MatterFactory()

    def silent(*args: Any, **kwargs: Any) -> None:
        raise DeadlineExceeded(QUOTED)

    monkeypatch.setattr(register_files, "locate", silent)
    failures.about(matter.pk)
    assert register_files.fetch("HTM_REGISTER", "doc:1").unreachable
    assert [(one.service, one.reason, one.matter_id) for one in noted] == [
        ("register", "TIMEOUT", str(matter.pk))
    ]


# -- the page -----------------------------------------------------------------------


@pytest.fixture
def administrator(client, settings):
    apply_admin_gate(settings)
    admin, secret = technical_admin()
    full_admin()
    verified(client, admin, secret)
    return client


def test_the_page_groups_by_kind_and_links_only_a_visible_teema(administrator):
    choose(administrator, factories.DepartmentHeadFactory())
    matter = factories.MatterFactory()
    seed([matter])
    failures.store([failure(matter_id="00000000-0000-4000-8000-000000000001")])
    body = administrator.get(reverse("haldus:failures")).content.decode()

    assert body.count('<details class="disclosure">') == 3
    for text in ("Mudeli võti puudub", "Käivita kohe", "Teema leht", "Lisa märkena", "3×", "Uus"):
        assert text in body
    assert matter.display_reference in body
    assert "00000000-0000-4000-8000-000000000001" not in body


def test_the_page_is_the_technical_administrators_and_says_when_empty(administrator, client):
    assert "Vigu ei ole." in administrator.get(reverse("haldus:failures")).content.decode()
    stranger = Client()
    assert stranger.get(reverse("haldus:failures")).status_code != 200


def test_an_error_on_a_real_page_keeps_the_role_and_not_the_person(administrator, monkeypatch):
    head = factories.DepartmentHeadFactory()
    choose(administrator, head)
    monkeypatch.setattr(failures_views, "kinds", _breaks)
    administrator.raise_request_exception = False
    assert administrator.get(reverse("haldus:failures")).status_code == 500

    row = RecordedFailure.objects.get()
    assert (row.page, row.route, row.role) == (
        "haldus:failures",
        "haldus:failures",
        UserRole.DEPARTMENT_HEAD,
    )
    values = " ".join(str(value) for value in RecordedFailure.objects.values_list().get())
    assert head.display_name not in values and str(head.pk) not in values


def test_every_reason_and_unknown_route_has_something_to_show():
    assert failures_views.page_label("no:such") == "no:such"
    assert failures_views.press_label("no:such", "POST") == "no:such"
    assert failures_views.service_label("riigikogu") == "Riigikogu"
    assert all(FailureReason(value).label for value in FailureReason.values)


# -- the daily message and the 90 days ----------------------------------------------


def _report(*, mark: bool = True) -> dict[str, str]:
    out = io.StringIO()
    call_command("failure_report", mark=mark, stdout=out)
    return dict(line.split("=", 1) for line in out.getvalue().splitlines())


def test_the_report_names_a_new_kind_once():
    failures.store([failure(), failure(matter_id="00000000-0000-4000-8000-000000000001")])
    said = "Mudeli võti puudub (AI abilised, Käivita kohe) 2x"
    for mark in (False, True):  # without the mark nothing is remembered
        assert _report(mark=mark) == {
            "new": "1",
            "new_text": said,
            "again": "0",
            "again_text": "",
        }
    failures.store([failure()])
    report = _report()
    assert (report["new"], report["again"]) == ("0", "0"), "an ordinary known kind stays quiet"
    failures.store([failure(route="haldus:failures", method="GET", reason="PROGRAM")])
    assert "Viga programmis" in _report()["new_text"]


def _known(days_ago: int) -> None:
    """One kind, met and told ``days_ago``."""
    at = timezone.now() - dt.timedelta(days=days_ago)
    failures.store([failure(at=at.isoformat())])
    _report()


@pytest.mark.parametrize(("days", "again"), [(6, "0"), (8, "1")])
def test_a_known_kind_is_named_when_it_comes_back_after_a_week(days, again):
    _known(days)
    failures.store([failure(release="another")])
    report = _report()
    assert (report["new"], report["again"]) == ("0", again)
    failures.store([failure()])
    assert _report()["again"] == "0", "back is said once"


def test_a_known_kind_is_named_when_it_is_frequent_since_the_last_message():
    _known(1)
    failures.store([failure()] * 19)
    assert _report()["again"] == "0"
    failures.store([failure()] * 12 + [failure(role="SPECIALIST")] * 8)
    report = _report()
    assert (report["new"], report["again"]) == ("0", "1")
    assert report["again_text"] == "Mudeli võti puudub (AI abilised, Käivita kohe) 20x"
    failures.store([failure()])
    assert _report()["again"] == "0"


def test_the_night_deletes_what_is_past_ninety_days():
    now = timezone.now()
    day = timezone.localdate(now)
    failures.store([failure()])
    failures.store([failure(route="old")])
    failures.store([failure(route="edge")])
    RecordedFailure.objects.filter(route="old").update(day=day - dt.timedelta(days=91))
    RecordedFailure.objects.filter(route="edge").update(day=day - dt.timedelta(days=90))

    assert nightly_maintenance.run(dry_run=True, now=now)["failures_deleted"] == 1
    assert nightly_maintenance.run(now=now)["failures_deleted"] == 1
    assert set(RecordedFailure.objects.values_list("route", flat=True)) == {
        "haldus:ai_helpers_run",
        "edge",
    }
