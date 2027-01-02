"""The one question each request job asks before it starts Django (docs/adr/0288).

The SQL is taken from `scripts/deploy/lib.sh` itself and put to the real tables, so a
renamed column or state fails here and not as a slower server. What matters is the one
direction: «NOTHING» is never said while there is something to do.
"""

from __future__ import annotations

import datetime as dt
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.utils import timezone

from app.data_export.models import ExportRequest, ExportState
from app.legacy_import import sync_admin
from app.legacy_import.sync_requests_models import (
    RUNNER_SILENT_AFTER_MINUTES,
    DataSyncRequest,
    DataSyncRunnerBeat,
    SyncRequestKind,
    SyncRequestLane,
    SyncRequestStatus,
)

ROOT = Path(settings.BASE_DIR)
BASH = shutil.which("bash") or "bash"
CRON = ROOT / "deploy" / "unraid-main" / "cron"
LANES = (SyncRequestLane.ONENOTE, SyncRequestLane.LOVABLE)


def question(function: str, *arguments: str) -> str:
    done = subprocess.run(  # noqa: S603 - a fixed interpreter and a repository script
        [BASH, "-c", '. scripts/deploy/lib.sh; "$@"', "-", function, *arguments],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=True,
    )
    return done.stdout


def put(sql: str) -> str:
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return cursor.fetchone()[0]


def ask_sync(onenote: str = "", lovable: str = "") -> str:
    return put(question("quick_sync_sql", onenote, lovable))


def ask_export() -> str:
    return put(question("quick_export_sql"))


@pytest.fixture
def person(db):
    return get_user_model().objects.create(email="haldur@example.invalid")


@pytest.fixture
def polled(db):
    """Both lanes' heartbeats as the application wrote them, an hour ago."""
    before = timezone.now() - dt.timedelta(hours=1)
    for lane in LANES:
        sync_admin.poll(lane, now=before)
    return before


def request_sync(person, kind=SyncRequestKind.ONENOTE_VERIFY, **values) -> DataSyncRequest:
    values.setdefault("requested_at", timezone.now())
    if kind == SyncRequestKind.LOVABLE_SYNC:
        values["mode_at_request"] = "COMPARE"
    return DataSyncRequest.objects.create(kind=kind, requested_by=person, reason="x", **values)


# -- the synchronisation ---------------------------------------------------------------


def test_with_no_request_it_says_nothing_and_writes_what_the_poll_would(polled):
    assert ask_sync() == "NOTHING"
    for lane in LANES:
        beat = DataSyncRunnerBeat.objects.get(lane=lane)
        assert timezone.now() - beat.seen_at < dt.timedelta(minutes=1)
        assert (beat.first_seen_at, beat.answer, beat.problem) == (
            polled,
            "NOT_DUE NO_REQUEST",
            "",
        )
        assert sync_admin.runner_status(lane).active


@pytest.mark.parametrize("kind", [SyncRequestKind.LOVABLE_SYNC, SyncRequestKind.ONENOTE_VERIFY])
@pytest.mark.parametrize(
    "state",
    [
        {},
        {"status": SyncRequestStatus.RUNNING, "claimed_at": timezone.now()},
        {"requested_at": timezone.now() - dt.timedelta(hours=9)},
    ],
    ids=["waiting", "running", "past its expiry"],
)
def test_any_open_request_goes_to_the_application(polled, person, kind, state):
    request_sync(person, kind, **state)
    assert ask_sync() == "ASK"
    seen = set(DataSyncRunnerBeat.objects.values_list("seen_at", flat=True))
    assert seen == {polled}, "the heartbeat is then the application's"


def test_a_request_made_after_the_question_is_found_by_the_next(polled, person):
    assert ask_sync() == "NOTHING"
    request_sync(person)
    assert ask_sync() == "ASK"


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_a_request_being_saved_during_the_question_is_found_by_the_next(person):
    """Its transaction is open when the question is put: not seen, not waited for, not lost."""
    import psycopg

    for lane in LANES:
        sync_admin.poll(lane)
    sql = question("quick_sync_sql", "", "")
    parameters = connection.get_connection_params()
    wanted = {k: parameters[k] for k in ("dbname", "user", "password", "host", "port")}
    with psycopg.connect(**wanted) as other:
        request = DataSyncRequest(
            kind=SyncRequestKind.ONENOTE_VERIFY,
            lane=SyncRequestLane.ONENOTE,
            requested_by=person,
            reason="x",
            requested_at=timezone.now(),
        )
        table = DataSyncRequest._meta
        fields = table.concrete_fields
        values = [f.get_db_prep_save(f.pre_save(request, True), connection) for f in fields]
        other.execute(
            f"INSERT INTO {table.db_table} ({', '.join(f.column for f in fields)}) "  # noqa: S608
            f"VALUES ({', '.join(['%s'] * len(fields))})",
            values,
        )
        assert put(sql) == "NOTHING"
        other.commit()
    assert put(sql) == "ASK"


def test_a_finished_request_is_nothing_to_do(polled, person):
    item = request_sync(person)
    item.status = SyncRequestStatus.EXPIRED
    item.save()
    assert ask_sync() == "NOTHING"


def test_a_missing_heartbeat_goes_to_the_application(polled):
    DataSyncRunnerBeat.objects.filter(lane=SyncRequestLane.ONENOTE).delete()
    assert ask_sync() == "ASK"


def test_a_changed_host_problem_goes_to_the_application_once(polled):
    assert ask_sync("", "HOST_PAUSED") == "ASK"
    sync_admin.poll(SyncRequestLane.LOVABLE, problem="HOST_PAUSED")
    assert ask_sync("", "HOST_PAUSED") == "NOTHING"
    assert DataSyncRunnerBeat.objects.get(lane="lovable").problem == "HOST_PAUSED"
    assert ask_sync() == "ASK", "and again when the pause ends"


def test_a_problem_is_only_ever_a_code():
    with pytest.raises(subprocess.CalledProcessError):
        question("quick_sync_sql", "", "x' OR '1'='1")


# -- the export --------------------------------------------------------------------------


def export(person, state, **values) -> ExportRequest:
    return ExportRequest.objects.create(
        requested_by=person, reason="x", requested_at=timezone.now(), state=state, **values
    )


@pytest.mark.parametrize("state", [ExportState.PENDING, ExportState.RUNNING])
def test_an_open_export_goes_to_the_application(person, state):
    assert ask_export() == "NOTHING"
    export(person, state)
    assert ask_export() == "ASK"


def test_finished_exports_are_named_until_their_days_are_over(person):
    tomorrow = timezone.now() + dt.timedelta(days=1)
    export(person, ExportState.READY, folder="juristid-eksport-a", expires_at=tomorrow)
    export(person, ExportState.DELETED, folder="juristid-eksport-b", expires_at=tomorrow)
    export(person, ExportState.FAILED)
    assert ask_export() == "NOTHING juristid-eksport-a"
    ExportRequest.objects.filter(state=ExportState.READY).update(
        expires_at=timezone.now() - dt.timedelta(minutes=1)
    )
    assert ask_export().startswith("ASK")


# -- the minutes --------------------------------------------------------------------------


def minutes(name: str) -> set[int]:
    lines = [
        line
        for line in (CRON / name).read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    ]
    assert len(lines) == 1
    found = re.fullmatch(r"(\d+)-59/(\d+)", lines[0].split()[0])
    assert found and lines[0].split()[1:5] == ["*"] * 4
    return set(range(int(found[1]), 60, int(found[2])))


def test_the_two_jobs_never_start_together_or_on_a_quarter_hour():
    sync, exports = minutes("juristid-lovable-sync.cron"), minutes("juristid-export.cron")
    assert (sync, exports) == ({17, 37, 57}, {9, 29, 49})
    assert not (sync | exports) & {0, 15, 30, 45}
    interval = 20
    assert 2 * interval < RUNNER_SILENT_AFTER_MINUTES < 3 * interval
