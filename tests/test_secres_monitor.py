"""`scripts/deploy/juristid-monitor.sh` (security review 2026-10-29, F-01…F-09).

Driven under bash with a stub `docker`, `curl` and `notify` on PATH, so the
wrapper's own logic is what is tested: which checks fail, that a failure is
sent once and its recovery once, that a dry run sends nothing and writes no
state, that the daily tier refuses to run without an RPO, and that a message
names counts and containers and never a value from the environment file.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
import yaml
from django.conf import settings

ROOT = Path(settings.BASE_DIR)
MONITOR = ROOT / "scripts" / "deploy" / "juristid-monitor.sh"
COMPOSE = ROOT / "deploy" / "unraid-main" / "compose.yml"
BASH = shutil.which("bash") or "bash"

DOCKER_STUB = r"""#!/usr/bin/env bash
# `inspect` answers for every container unless STUB_DOWN names it; `exec`,
# `logs` and `compose exec` answer the monitor's questions from variables.
case "$1 $2" in
  "inspect -f")
    name="${@: -1}"
    case " ${STUB_DOWN:-} " in
      *" ${name#juristid-main-} "*) printf 'exited none\n'; exit 0 ;;
    esac
    printf 'running healthy\n'; exit 0 ;;
  "exec -i")
    # The update watch's hand-over (docs/adr/0256): keep what came on stdin.
    case "$*" in
      *record_update_watch*)
        cat > "${STUB_HANDOVER_BODY:-/dev/null}"
        printf '%s\n' "$*" >> "${STUB_HANDOVER_ARGS:-/dev/null}"
        exit "${STUB_HANDOVER_RC:-0}" ;;
    esac
    exit 0 ;;
  "exec --env-file")
    # The update assessment (docs/adr/0256 amendment): its answer line.
    case "$*" in
      *assess_software_updates*)
        printf '%s\n' "${STUB_ASSESSMENT:-}"
        printf '%s\n' "$*" >> "${STUB_ASSESSMENT_ARGS:-/dev/null}"
        exit 0 ;;
    esac
    exit 0 ;;
  "exec juristid-main-worker") printf '%s\n' "${STUB_WORKER_STATE:-}"; exit 0 ;;
  "exec "*) exit "${STUB_PG_ISREADY:-0}" ;;
  "logs "*) printf '%s\n' "${STUB_LOG_LINES:-}"; exit 0 ;;
  "compose "*)
    case "$*" in
      *production_status*)
        if [ -n "${STUB_STATUS_ANSWER+x}" ]; then
          printf '%s\n' "$STUB_STATUS_ANSWER"; exit "${STUB_STATUS_RC:-0}"
        fi
        if [ "${STUB_STATUS:-ok}" = fail ]; then
          printf 'Deployment readiness   PASS\nSearch freshness       FAIL\n\n'
          printf 'Overall                FAIL\n'; exit 1
        fi
        printf 'Deployment readiness   PASS\n\nOverall                PASS\n'; exit 0 ;;
      *audit_failures*)
        printf 'gate_failed=%s\ngate_locked_out=%s\nadmin_step_up_failed=0\n' \
          "${STUB_GATE_FAILED:-0}" "${STUB_LOCKED_OUT:-0}"
        printf 'mcp_refresh_reuse=%s\nmcp_suspended=0\nemergency_disabled=0\n' "${STUB_REUSE:-0}"
        printf 'write_commit_refused=0\nindicators=\n'; exit 0 ;;
      *check_evidence_integrity*) exit "${STUB_EVIDENCE:-0}" ;;
      *version*) printf 'Docker Compose version stub\n'; exit 0 ;;
    esac
    exit 0 ;;
  *) exit 0 ;;
esac
"""

CURL_STUB = r"""#!/usr/bin/env bash
# `-o FILE -w '%{http_code}'`: write the body, print the code.
out=""; code="${STUB_HTTP_CODE:-200}"
while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift 2 ;; *) shift ;; esac; done
# STUB_CURL_BODY, when set, is the body instead (the update watch's issue list).
if [ -n "$out" ]; then
  if [ -n "${STUB_CURL_BODY:-}" ]; then printf '%s' "$STUB_CURL_BODY" > "$out"
  else printf '{"status": "%s"}' "${STUB_HTTP_STATUS:-ok}" > "$out"; fi
fi
printf '%s' "$code"
"""

NOTIFY_STUB = r"""#!/usr/bin/env bash
# Append one line per call: importance | subject | description.
subject=""; description=""; importance=""
while [ $# -gt 0 ]; do
  case "$1" in
    -s) subject="$2"; shift 2 ;;
    -d) description="$2"; shift 2 ;;
    -i) importance="$2"; shift 2 ;;
    *) shift ;;
  esac
done
printf '%s | %s | %s\n' "$importance" "$subject" "$description" >> "$STUB_NOTIFY_LOG"
exit "${STUB_NOTIFY_RC:-0}"
"""


@pytest.fixture
def world(tmp_path: Path) -> dict:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("docker", DOCKER_STUB), ("curl", CURL_STUB), ("notify", NOTIFY_STUB)):
        stub = bin_dir / name
        stub.write_text(body, encoding="utf-8", newline="\n")
        stub.chmod(0o755)
    data = tmp_path / "appdata"
    (data / "evidence").mkdir(parents=True)
    backups = tmp_path / "backups"
    (backups / "sets").mkdir(parents=True)
    dumps = tmp_path / "dumps"
    dumps.mkdir()
    sync_logs = tmp_path / "sync-logs"
    sync_logs.mkdir()
    state = tmp_path / "state"
    notify_log = tmp_path / "notify.log"
    env_file = tmp_path / "monitor.env"
    env_file.write_text(
        "\n".join(
            [
                "MONITOR_PROJECT=juristid-main",
                f"MONITOR_COMPOSE_FILE={COMPOSE}",
                f"MONITOR_DATA_ROOT={data}",
                f"MONITOR_BACKUP_ROOT={backups}",
                "MONITOR_HEALTHZ_URL=https://example.test/healthz",
                f"MONITOR_DUMP_DIR={dumps}",
                f"MONITOR_SYNC_LOG_DIR={sync_logs}",
                "MONITOR_MCP_PROFILE_ON=1",
                "MONITOR_RPO_HOURS=24",
                "MONITOR_FREE_GIB_WARN=0",
                "MONITOR_FREE_GIB_CRIT=0",
                f"MONITOR_NOTIFY={bin_dir / 'notify'}",
                "",
            ]
        ),
        encoding="utf-8",
        newline="\n",
    )
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "STUB_NOTIFY_LOG": str(notify_log),
    }
    return {
        "env": env,
        "env_file": env_file,
        "state": state,
        "data": data,
        "notify_log": notify_log,
        "backups": backups,
        "dumps": dumps,
        "sync_logs": sync_logs,
    }


def _run(world: dict, *arguments: str, **overrides: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - a fixed interpreter and a repository path
        [
            BASH,
            str(MONITOR),
            "--env-file",
            str(world["env_file"]),
            "--state-dir",
            str(world["state"]),
            *arguments,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        env={**world["env"], **overrides},
        check=False,
    )


def _sent(world: dict) -> list[str]:
    log: Path = world["notify_log"]
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def _fresh_set(world: dict, stamp: str) -> None:
    directory = world["backups"] / "sets" / stamp
    directory.mkdir()
    for name in ("database.dump", "manifest.json", "SHA256SUMS"):
        (directory / name).write_text("x", encoding="utf-8")


def _stamp(hours_ago: int) -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(time.time() - hours_ago * 3600))


# -- arguments ---------------------------------------------------------------


def test_it_refuses_without_a_tier_an_env_file_or_a_state_dir(world: dict) -> None:
    for arguments in (
        (),
        ("--tier", "fast"),
        ("--tier", "nightly", "--env-file", str(world["env_file"])),
    ):
        result = subprocess.run(  # noqa: S603
            [BASH, str(MONITOR), *arguments],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=60,
            env=world["env"],
            check=False,
        )
        assert result.returncode == 1, (arguments, result.stderr)
    assert not _sent(world)


def test_the_daily_tier_refuses_without_an_rpo(world: dict) -> None:
    text = world["env_file"].read_text(encoding="utf-8").replace("MONITOR_RPO_HOURS=24\n", "")
    world["env_file"].write_text(text, encoding="utf-8", newline="\n")
    result = _run(world, "--tier", "daily")
    assert result.returncode == 1
    assert "MONITOR_RPO_HOURS" in result.stderr
    assert "decision" in result.stderr
    fast = _run(world, "--tier", "fast")
    assert fast.returncode == 0, fast.stderr


# -- fast tier -----------------------------------------------------------------


def test_a_healthy_stack_sends_nothing_and_records_ok(world: dict) -> None:
    result = _run(world, "--tier", "fast")
    assert result.returncode == 0, result.stderr
    assert _sent(world) == []
    # State is written on a transition only, so a check that was never
    # anything but ok has no file; the daily repeat of a persisting WARN
    # reads the file's age, which a write per run would reset.
    for key in ("containers", "healthz", "db", "space"):
        state = world["state"] / key
        assert not state.exists() or state.read_text(encoding="utf-8").strip() == "ok"


def _sent_log(world: dict) -> list[str]:
    log: Path = world["state"] / "sent.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def test_every_notification_is_recorded_with_the_notifiers_exit_status(world: dict) -> None:
    """TQ-D1-04: cron discards the output, so the state directory says what was sent."""
    assert _run(world, "--tier", "fast").returncode == 0
    assert _sent_log(world) == []  # a healthy run sends nothing and records nothing

    assert _run(world, "--tier", "fast", STUB_DOWN="worker").returncode == 0
    assert _run(world, "--tier", "fast", STUB_NOTIFY_RC="3").returncode == 0
    lines = _sent_log(world)
    assert [line.split(" ", 1)[1] for line in lines] == [
        "CRIT containers notify_rc=0",
        "recovered containers notify_rc=3",
    ]
    assert all(line[:4].isdigit() and line[19] == "Z" for line in lines)
    assert "worker(exited" not in "".join(lines)  # never the message itself


def test_a_dry_run_records_no_notification(world: dict) -> None:
    assert _run(world, "--tier", "fast", "--dry-run", STUB_DOWN="worker").returncode == 0
    assert _sent_log(world) == []


def test_a_dead_container_is_sent_once_and_its_recovery_once(world: dict) -> None:
    first = _run(world, "--tier", "fast", STUB_DOWN="worker")
    assert first.returncode == 0, first.stderr
    second = _run(world, "--tier", "fast", STUB_DOWN="worker")
    assert second.returncode == 0
    sent = _sent(world)
    assert len(sent) == 1, sent
    assert sent[0].startswith("alert | CRIT containers | ")
    assert "worker(exited" in sent[0]

    third = _run(world, "--tier", "fast")
    assert third.returncode == 0
    sent = _sent(world)
    assert len(sent) == 2, sent
    assert sent[1].startswith("normal | recovered containers | ")


def test_a_helper_that_does_not_stay_up_is_critical_though_its_container_runs(world: dict) -> None:
    """docs/adr/0284: the parent starts it again, so Docker sees nothing wrong."""
    well = "searchindex running 0\nintake-sweeper starting 2\nnotifications running 0"
    _run(world, "--tier", "fast", STUB_WORKER_STATE=well)
    assert _sent(world) == []
    ended = well.replace("intake-sweeper starting 2", "intake-sweeper waiting 3")
    _run(world, "--tier", "fast", STUB_WORKER_STATE=ended)
    (sent,) = _sent(world)
    assert "intake-sweeper(waiting, 3 failed starts)" in sent
    assert "searchindex" not in sent and "notifications" not in sent
    _run(world, "--tier", "fast", STUB_WORKER_STATE=well)
    assert len(_sent(world)) == 2  # and its recovery


def test_the_mcp_trio_is_expected_only_while_the_profile_is_on(world: dict) -> None:
    result = _run(world, "--tier", "fast", STUB_DOWN="mcp-tunnel")
    assert result.returncode == 0
    assert any("mcp-tunnel(exited" in line for line in _sent(world))

    text = (
        world["env_file"]
        .read_text(encoding="utf-8")
        .replace("MONITOR_MCP_PROFILE_ON=1", "MONITOR_MCP_PROFILE_ON=0")
    )
    world["env_file"].write_text(text, encoding="utf-8", newline="\n")
    result = _run(world, "--tier", "fast", STUB_DOWN="mcp-tunnel")
    assert result.returncode == 0
    assert _sent(world)[-1].startswith("normal | recovered containers")


def test_the_virus_scanner_is_expected_only_while_it_is_meant_to_run(world: dict) -> None:
    """docs/adr/0270: absent is fine until the operator switches the profile on."""
    result = _run(world, "--tier", "fast", STUB_DOWN="clamav")
    assert result.returncode == 0
    assert not any("clamav" in line for line in _sent(world))

    with world["env_file"].open("a", encoding="utf-8", newline="\n") as env_file:
        env_file.write("MONITOR_SCANNER_PROFILE_ON=1\n")
    _run(world, "--tier", "fast", STUB_DOWN="clamav")
    assert any("clamav(exited" in line for line in _sent(world))


def test_a_degraded_healthz_and_a_dead_database_are_critical(world: dict) -> None:
    result = _run(
        world,
        "--tier",
        "fast",
        STUB_HTTP_CODE="503",
        STUB_HTTP_STATUS="degraded",
        STUB_PG_ISREADY="2",
    )
    assert result.returncode == 0, result.stderr
    sent = _sent(world)
    assert any(line.startswith("alert | CRIT healthz | ") and "HTTP 503" in line for line in sent)
    assert any(line.startswith("alert | CRIT db | ") for line in sent)


# -- while an update has the site closed (docs/adr/0273) --------------------


@pytest.fixture
def update(world: dict, tmp_path: Path):
    """`update(began)`: a live process under the updater's name holds the host lock."""
    lock = tmp_path / "host-lock"
    lock.mkdir()
    state = world["data"] / "update"
    state.mkdir()
    script = tmp_path / "juristid-update.sh"
    script.write_text(
        'printf "owner=update pid=%s x\\n" "$$" >"$1/owner.new"; mv "$1/owner.new" "$1/owner"\n'
        "while :; do sleep 0.2; done\n",
        encoding="utf-8",
        newline="\n",
    )
    started: list[subprocess.Popen[bytes]] = []

    def begin(*, minutes_ago: int = 5, alive: bool = True, name: Path = script) -> dict[str, str]:
        began = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(time.time() - minutes_ago * 60))
        (state / "journal").write_text(
            f"PHASE=changing\nATTEMPT={state.as_posix()}/attempts/5-{began}.AbC123\n",
            encoding="utf-8",
            newline="\n",
        )
        process = subprocess.Popen([BASH, name.as_posix(), lock.as_posix()])  # noqa: S603
        started.append(process)
        for _ in range(100):
            if (lock / "owner").exists():
                break
            time.sleep(0.1)
        if not alive:
            process.kill()
            process.wait()
        return {"JURISTID_HOST_LOCK": lock.as_posix(), "STUB_HTTP_CODE": "503"}

    yield begin
    for process in started:
        process.kill()
        process.wait()


CLOSED = "web intake-reader worker intake-parser batch-parser"


def test_a_running_update_is_no_alarm(world: dict, update) -> None:
    done = _run(world, "--tier", "fast", STUB_DOWN=CLOSED, **update())
    assert done.returncode == 0, done.stderr
    assert _sent(world) == []
    # And no «ok» either: an alarm from before the update is not called off by it.
    assert not (world["state"] / "containers").exists()
    assert not (world["state"] / "healthz").exists()


def test_the_services_an_update_stops_are_those_on_our_image() -> None:
    services = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    ours = {n for n, s in services.items() if s["image"].startswith("juristid-main-web:")}
    named = re.search(r'^UPDATED_SERVICES="(.*)"$', MONITOR.read_text(encoding="utf-8"), re.M)
    assert named is not None
    # `migrate` runs one command and goes; nobody expects to find it running.
    assert set(named[1].split()) == ours - {"migrate"}


def test_a_running_update_hides_nothing_else(world: dict, update) -> None:
    _run(world, "--tier", "fast", STUB_DOWN=f"{CLOSED} db tunnel", STUB_PG_ISREADY="2", **update())
    sent = _sent(world)
    [containers] = [line for line in sent if "CRIT containers" in line]
    assert " db(" in containers and " tunnel(" in containers and " web(" not in containers
    assert any("CRIT db" in line for line in sent)


@pytest.mark.parametrize("why", ["dead", "too long", "a person", "no journal", "another process"])
def test_an_update_that_does_not_run_is_an_alarm(world: dict, update, tmp_path, why: str) -> None:
    other = tmp_path / "something-else.sh"
    other.write_bytes((tmp_path / "juristid-update.sh").read_bytes())
    change: dict = {
        "dead": {"alive": False},
        "too long": {"minutes_ago": 121},
        "another process": {"name": other},
    }.get(why, {})
    overrides = update(**change)
    if why == "a person":
        (world["data"] / "update" / "NEEDS-A-PERSON").write_text("x")
    if why == "no journal":
        (world["data"] / "update" / "journal").unlink()
    _run(world, "--tier", "fast", STUB_DOWN=CLOSED, **overrides)
    sent = _sent(world)
    assert any("CRIT containers" in line and " web(" in line for line in sent)
    assert any("CRIT healthz" in line for line in sent)


def test_a_dry_run_prints_and_neither_sends_nor_writes_state(world: dict) -> None:
    result = _run(world, "--tier", "fast", "--dry-run", STUB_DOWN="web")
    assert result.returncode == 0, result.stderr
    assert "DRY-RUN notify [CRIT] containers" in result.stdout
    assert _sent(world) == []
    assert not (world["state"] / "containers").exists()


# -- daily tier ----------------------------------------------------------------


def test_a_stale_backup_set_is_a_warning_and_a_fresh_one_recovers_it(world: dict) -> None:
    _fresh_set(world, _stamp(100))
    result = _run(world, "--tier", "daily")
    assert result.returncode == 0, result.stderr
    sent = _sent(world)
    assert any(line.startswith("warning | WARN backup_age | ") for line in sent), sent

    _fresh_set(world, _stamp(1))
    result = _run(world, "--tier", "daily")
    assert result.returncode == 0
    assert any(line.startswith("normal | recovered backup_age | ") for line in _sent(world))


def test_no_set_at_all_is_critical_and_a_partial_is_a_warning(world: dict) -> None:
    (world["backups"] / "sets" / f"{_stamp(3)}.partial").mkdir()
    result = _run(world, "--tier", "daily")
    assert result.returncode == 0, result.stderr
    sent = _sent(world)
    assert any(line.startswith("alert | CRIT backup_age | ") for line in sent), sent
    assert any(
        line.startswith("warning | WARN partials | ") and "1 unfinished" in line for line in sent
    )


def test_the_dump_age_and_the_sync_log_are_read_from_the_files(world: dict) -> None:
    _fresh_set(world, _stamp(1))
    old = world["dumps"] / "juristid-main-db-juristid-20260101T230001Z.sql.gz"
    old.write_bytes(b"x")
    os.utime(old, (time.time() - 40 * 3600, time.time() - 40 * 3600))
    log = world["sync_logs"] / "20261029T211500Z-scheduled.log"
    log.write_text(
        "2026-10-29T21:15:00Z START\n"
        "2026-10-29T21:15:09Z FAIL web is not healthy (absent)\n"
        "2026-10-29T21:15:09Z END rc=1\n",
        encoding="utf-8",
        newline="\n",
    )
    result = _run(world, "--tier", "daily")
    assert result.returncode == 0, result.stderr
    sent = _sent(world)
    assert any("WARN dump_age" in line and "40h old" in line for line in sent), sent
    assert any("WARN lovable" in line and "web is not healthy" in line for line in sent), sent


def test_status_errors_and_auth_thresholds(world: dict) -> None:
    _fresh_set(world, _stamp(1))
    result = _run(
        world,
        "--tier",
        "daily",
        STUB_STATUS="fail",
        STUB_LOG_LINES="2026-10-29 10:00:00 ERROR app.core something\nok line",
        STUB_GATE_FAILED="25",
        STUB_LOCKED_OUT="4",
        STUB_REUSE="1",
    )
    assert result.returncode == 0, result.stderr
    sent = _sent(world)
    assert any(
        "WARN status-search_freshness" in line and "Search freshness" in line for line in sent
    ), sent
    assert any("WARN errors" in line and "web=1" in line for line in sent), sent
    auth = [line for line in sent if "WARN auth" in line]
    assert auth, sent
    assert "gate failures 25" in auth[0]
    assert "gate lockouts 4" in auth[0]
    assert "refresh-token reuse 1" in auth[0]


def test_messages_name_checks_and_counts_only(world: dict) -> None:
    _fresh_set(world, _stamp(100))
    _run(world, "--tier", "fast", STUB_DOWN="web", STUB_HTTP_CODE="000")
    _run(world, "--tier", "daily", STUB_GATE_FAILED="99")
    for line in _sent(world):
        assert "example.test" not in line, "the URL from the environment file reached a message"
        assert str(world["env_file"]) not in line


# -- weekly tier ---------------------------------------------------------------


def test_the_weekly_tier_sends_a_digest_and_warns_on_integrity(world: dict) -> None:
    _fresh_set(world, _stamp(1))
    result = _run(world, "--tier", "weekly", STUB_EVIDENCE="1")
    assert result.returncode == 0, result.stderr
    sent = _sent(world)
    assert any(line.startswith("warning | WARN evidence | ") for line in sent), sent
    assert any(
        line.startswith("normal | INFO digest | ") and "1 backup sets" in line for line in sent
    )


# -- a red row of production_status is told by itself (docs/adr/0196, 2026-12-24) --------


def _status(world: dict, rc: int | None = None, **rows: bool) -> list[str]:
    """One daily run with these rows (True: PASS); what it sent about production_status."""
    ok = all(rows.values())
    lines = [
        f"{name.replace('_', ' '):<26}{'PASS' if good else 'FAIL'}" for name, good in rows.items()
    ]
    lines += ["", f"{'Overall':<26}{'PASS' if ok else 'FAIL'}"]
    return _answer(world, "\n".join(lines), (0 if ok else 1) if rc is None else rc)


def _answer(world: dict, text: str, rc: int) -> list[str]:
    before = len(_sent(world))
    result = _run(world, "--tier", "daily", STUB_STATUS_ANSWER=text, STUB_STATUS_RC=str(rc))
    assert result.returncode == 0, result.stderr
    return [line.split(" | ")[1] for line in _sent(world)[before:] if " status" in line]


def _age(world: dict, key: str, seconds: int) -> None:
    moment = time.time() - seconds
    os.utime(world["state"] / key, (moment, moment))


def test_a_new_red_row_is_told_beside_an_old_one_and_each_recovers_alone(world: dict) -> None:
    assert _status(world, Nightly_cycle=False, Export=True) == ["WARN status-nightly_cycle"]
    assert _status(world, Nightly_cycle=False, Export=False) == ["WARN status-export"]
    assert _status(world, Nightly_cycle=False, Export=False) == []
    assert _status(world, Nightly_cycle=True, Export=False) == ["recovered status-nightly_cycle"]
    assert _status(world, Nightly_cycle=True, Export=True) == ["recovered status-export"]


@pytest.mark.parametrize(
    ("text", "rc"),
    [
        ("", 1),
        ("Error response from daemon: container is not running", 1),
        ("Nightly cycle             FAIL", 137),
        ("Nightly cycle             PASS\n\nOverall                   PASS", 124),
        ("Nightly cycle             FAIL\n\nOverall                   FAIL", 0),
        ("Overall                   FAIL", 1),
    ],
    ids=["nothing", "no-container", "cut-off", "passed-but-failed", "failed-but-passed", "no-rows"],
)
def test_an_answer_that_is_not_the_whole_list_leaves_every_row_as_it_was(
    world: dict, text: str, rc: int
) -> None:
    _status(world, Nightly_cycle=False, Export=True)
    assert _answer(world, text, rc) == ["WARN status"]
    assert (world["state"] / "status-nightly_cycle").read_text(encoding="utf-8") == "WARN\n"
    # It answers again: the command recovers, the row that is still red is not new.
    assert _status(world, Nightly_cycle=False, Export=True) == ["recovered status"]


def test_a_row_that_a_release_dropped_loses_its_state(world: dict) -> None:
    _status(world, Old_row=False, Export=True)
    assert _status(world, Export=True) == []
    assert not (world["state"] / "status-old_row").exists()
    assert _status(world, Old_row=False, Export=True) == ["WARN status-old_row"]


def test_every_row_has_a_state_of_its_own(world: dict) -> None:
    """The command's real labels, as it prints them: no two share a state."""
    from app.core import production_status

    source = Path(production_status.__file__).read_text(encoding="utf-8")
    labels = set(re.findall(r'(?:label = |CheckResult\(\s*"[a-z_]+",\s*)"([A-Z][^"]+)"', source))
    assert len(labels) == len(production_status.CHECKS), labels
    report = production_status.StatusReport(
        checks=tuple(production_status.CheckResult(name, name, False) for name in sorted(labels))
    )
    sent = _answer(world, "\n".join(production_status.render(report)), 1)
    assert len(sent) == len(set(sent)) == len(labels), sent
    assert "WARN status-backup_set_l2" in sent


def test_a_row_that_names_a_register_is_one_row(world: dict) -> None:
    red = "Register reading: Õigusaktid, EIS FAIL\n\nOverall                   FAIL"
    assert _answer(world, red, 1) == ["WARN status-register_reading"]
    assert any("Õigusaktid, EIS fails" in line for line in _sent(world))
    assert _status(world, Register_reading=True) == ["recovered status-register_reading"]


@pytest.mark.parametrize(("seconds", "told"), [(86_400 - 20, True), (12 * 3600, False)])
def test_a_daily_run_a_few_seconds_early_still_reminds(
    world: dict, seconds: int, told: bool
) -> None:
    _status(world, Export=False)
    _age(world, "status-export", seconds)
    assert _status(world, Export=False) == (["WARN status-export"] if told else [])
    assert _status(world, Export=False) == []  # once a day, not per run


def test_a_dry_run_changes_no_rows_state(world: dict) -> None:
    _status(world, Old_row=False, Export=True)
    text = "Export                    FAIL\n\nOverall                   FAIL"
    _run(world, "--tier", "daily", "--dry-run", STUB_STATUS_ANSWER=text, STUB_STATUS_RC="1")
    assert (world["state"] / "status-old_row").exists()
    assert not (world["state"] / "status-export").exists()
