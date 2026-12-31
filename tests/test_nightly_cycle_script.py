"""`scripts/deploy/juristid-nightly-cycle.sh`, run for real against a synthetic host.

The coordinated nightly cycle (docs/adr/0229) starts the night's jobs that cron
used to start one by one. These run the script itself with a fake `docker` (which
records every step and answers `nightly_outcome` from small files), a fake Lovable
sync script under the synthetic appdata, and a fake `flock` that really excludes:
it keys a lock directory on the file behind the descriptor and its holder's pid, so
two processes — the cycle and a release — contend as they would on the host. The
clock is fixed (`JURISTID_NIGHTLY_NOW`). Nothing reaches Docker, Lovable, a register
or a database. All data here is synthetic.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import stat
import subprocess
import threading
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from django.conf import settings

ROOT = Path(settings.BASE_DIR)
SCRIPT = ROOT / "scripts" / "deploy" / "juristid-nightly-cycle.sh"
LIB = ROOT / "scripts" / "deploy" / "lib.sh"
BASH = shutil.which("bash") or "bash"
REAL_MV = shutil.which("mv") or "mv"
REAL_LN = shutil.which("ln") or "ln"
TALLINN = ZoneInfo("Europe/Tallinn")

# `docker exec … manage.py <command>` and `docker exec … python -m
# app.core.nightly_bounded run --step S --seconds B … -- <command>` (ADR 0231):
# recorded, answered with `rc-<command>`; the supervisor's line goes to `runs`.
# `nightly_bounded status --step S` answers 3 (alive) while `alive-<S>` exists;
# `stop` removes it, or answers 70 (stuck) while `stuck-<S>` exists; both are
# recorded in `bounded`. `docker inspect` answers "true" (the container runs).
# `nightly_outcome --step S` prints `outcome-<S>` (a JSON object) or SUCCEEDED.
# `block-<command>` makes a command wait until that file is removed (≤ 20 s).
FAKE_DOCKER = r"""#!/usr/bin/env bash
if [ "$1" = inspect ]; then echo true; exit 0; fi
[ "$1" = exec ] || exit 97
args=("$@"); cmd=""; step=""; verb=""
for ((i = 0; i < ${#args[@]}; i++)); do
  [ "${args[$i]}" = manage.py ] && cmd="${args[$((i + 1))]}"
  [ "${args[$i]}" = app.core.nightly_bounded ] && verb="${args[$((i + 1))]}"
  [ "${args[$i]}" = --step ] && step="${args[$((i + 1))]}"
  [ "${args[$i]}" = -- ] && [ -z "$cmd" ] && cmd="${args[$((i + 1))]}"
done
if [ "$verb" = status ]; then
  echo "status $step" >> "$FAKE_DIR/bounded"
  [ -e "$FAKE_DIR/alive-$step" ] && exit 3
  exit 0
fi
if [ "$verb" = stop ]; then
  echo "stop $step" >> "$FAKE_DIR/bounded"
  [ -e "$FAKE_DIR/stuck-$step" ] && exit 70
  rm -f "$FAKE_DIR/alive-$step"
  exit 0
fi
[ "$verb" = run ] && echo "$step ${args[*]}" >> "$FAKE_DIR/runs"
if [ "$cmd" = nightly_outcome ]; then
  echo "ask $step" >> "$FAKE_DIR/calls"
  echo "$step ${args[*]}" >> "$FAKE_DIR/asks"
  [ -e "$FAKE_DIR/no-outcome" ] && exit 1
  if [ -e "$FAKE_DIR/outcome-$step" ]; then body="$(cat "$FAKE_DIR/outcome-$step")"
  else body='{"outcome": "SUCCEEDED", "reason": "", "step": "'"$step"'"}'; fi
  echo "NIGHTLY-OUTCOME $body"
  exit 0
fi
echo "start $cmd" >> "$FAKE_DIR/calls"
# The lane that started this command dies with it (the host killed it). The
# lane is the parent of the `timeout` that runs this client.
[ -e "$FAKE_DIR/kill-lane-$cmd" ] && kill -9 "$(awk '{print $4}' "/proc/$PPID/stat")"
[ "$cmd" = watch_government_agenda ] && touch "$FAKE_DIR/agenda-started"
if [ "$cmd" = watch_registers ] && [ -e "$FAKE_DIR/wait-for-agenda" ]; then
  for _ in $(seq 1 100); do [ -e "$FAKE_DIR/agenda-started" ] && break; sleep 0.1; done
  [ -e "$FAKE_DIR/agenda-started" ] || exit 3
fi
for _ in $(seq 1 200); do [ -e "$FAKE_DIR/block-$cmd" ] || break; sleep 0.1; done
echo "ran $cmd"
[ "$cmd" = watch_government_agenda ] && echo 'OUTCOME-JSON {"errors": 0, "judged": 0, "stored": 0}'
echo "end $cmd" >> "$FAKE_DIR/calls"
if [ -e "$FAKE_DIR/rc-$cmd" ]; then exit "$(cat "$FAKE_DIR/rc-$cmd")"; fi
exit 0
"""
# A flock that excludes across processes: the lock is a directory beside the file
# behind the descriptor, owned by the pid that holds the descriptor (our parent).
# A dead holder's lock is free, as the kernel's would be. -n, -w SECONDS and -u.
FAKE_FLOCK = r"""#!/usr/bin/env bash
nb=0; wait=0; unlock=0
while [ $# -gt 1 ]; do
  case "$1" in -n) nb=1 ;; -w) wait="$2"; shift ;; -u) unlock=1 ;; esac; shift
done
path="$(readlink "/proc/self/fd/$1")" || exit 2
held="$path.held"
if [ "$unlock" = 1 ]; then rm -rf "$held"; exit 0; fi
deadline=$((SECONDS + ${wait%.*}))
while :; do
  if mkdir "$held" 2>/dev/null; then echo "$PPID" > "$held/pid"; exit 0; fi
  holder="$(cat "$held/pid" 2>/dev/null || true)"
  [ "$holder" = "$PPID" ] && exit 0
  # A dead holder (or a zombie nobody has reaped yet) holds nothing.
  if [ -n "$holder" ] && { ! kill -0 "$holder" 2>/dev/null ||
    [ "$(awk '{print $3}' "/proc/$holder/stat" 2>/dev/null)" = Z ]; }; then
    rm -rf "$held"; continue
  fi
  [ "$nb" = 1 ] && exit 1
  [ "$SECONDS" -ge "$deadline" ] && exit 1
  sleep 0.2
done
"""
FAKE_SYNC = r"""#!/usr/bin/env bash
echo "start lovable $*" >> "$FAKE_DIR/calls"
for _ in $(seq 1 200); do [ -e "$FAKE_DIR/block-lovable" ] || break; sleep 0.1; done
echo "end lovable" >> "$FAKE_DIR/calls"
if [ -e "$FAKE_DIR/rc-lovable" ]; then exit "$(cat "$FAKE_DIR/rc-lovable")"; fi
exit 0
"""

# 2026-01-14 is a Wednesday in winter (UTC+2); 2026-07-01 a Wednesday in summer.
WINTER_MIDNIGHT = "2026-01-14T22:00:00Z"
WINTER_OTHER = "2026-01-14T21:00:00Z"
SUMMER_MIDNIGHT = "2026-07-01T21:00:00Z"
SUMMER_OTHER = "2026-07-01T22:00:00Z"
WINTER_NIGHT = "2026-01-15"


def _executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


def _epoch(moment: str) -> str:
    return str(int(dt.datetime.fromisoformat(moment.replace("Z", "+00:00")).timestamp()))


@pytest.fixture
def host(tmp_path: Path) -> dict[str, Path]:
    appdata = tmp_path / "appdata"
    (appdata / "config").mkdir(parents=True)
    (appdata / "config" / "register-watch.env").write_text("REGISTER=x\n", encoding="utf-8")
    _executable(appdata / "repo" / "scripts" / "deploy" / "juristid-lovable-sync.sh", FAKE_SYNC)
    bin_dir = tmp_path / "bin"
    _executable(bin_dir / "docker", FAKE_DOCKER)
    _executable(bin_dir / "flock", FAKE_FLOCK)
    fake = tmp_path / "fake"
    fake.mkdir()
    return {
        "tmp": tmp_path,
        "appdata": appdata,
        "bin": bin_dir,
        "fake": fake,
        "nightly": appdata / "nightly",
        "state": appdata / "nightly" / "state",
        "lock": tmp_path / "host-lock",
        "cycle_lock": tmp_path / "cycle.lock",
    }


def _env(host: dict[str, Path], now: str) -> dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = f"{host['bin']}{os.pathsep}{env.get('PATH', '')}"
    env["FAKE_DIR"] = str(host["fake"])
    env["JURISTID_NIGHTLY_APPDATA"] = str(host["appdata"])
    env["JURISTID_NIGHTLY_NOW"] = _epoch(now)
    env["JURISTID_CYCLE_LOCK"] = str(host["cycle_lock"])
    env["JURISTID_SYNC_LOCK"] = str(host["tmp"] / "sync.lock")
    env["JURISTID_HOST_LOCK"] = str(host["lock"])
    env["JURISTID_NIGHTLY_LOCK_WAIT_SECONDS"] = "2"
    env["JURISTID_NIGHTLY_LOCK_RETRY_SECONDS"] = "1"
    env["REAL_MV"] = Path(REAL_MV).as_posix()
    env["REAL_LN"] = Path(REAL_LN).as_posix()
    return env


def run(
    host: dict[str, Path], *arguments: str, now: str = WINTER_MIDNIGHT, **extra: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - a fixed interpreter and a repository script
        [BASH, str(SCRIPT), *arguments],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        env={**_env(host, now), **extra},
    )


def start(host: dict[str, Path], *arguments: str, now: str = WINTER_MIDNIGHT) -> subprocess.Popen:
    return subprocess.Popen(  # noqa: S603
        [BASH, str(SCRIPT), *arguments],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=_env(host, now),
    )


def release_takes_the_cycle_lock(host: dict[str, Path], hold_until: Path | None = None):
    """What a release kit does (ADR 0229, kit snippet): `take_cycle_lock release`."""
    hold = f'while [ -e "{hold_until.as_posix()}" ]; do sleep 0.1; done' if hold_until else ":"
    script = (
        f'. "{LIB.as_posix()}"; rc=0; take_cycle_lock release-d2 || rc=$?; '
        f'echo "rc=$rc owner=$(cycle_lock_owner)"; {hold}; exit $rc'
    )
    return subprocess.Popen(  # noqa: S603
        [BASH, "-c", script],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=_env(host, WINTER_MIDNIGHT),
    )


def _wait_for(path: Path, seconds: float = 30) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists():
        assert time.monotonic() < deadline, f"{path} never appeared"
        time.sleep(0.1)


def calls(host: dict[str, Path]) -> list[str]:
    path = host["fake"] / "calls"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def started(host: dict[str, Path]) -> list[str]:
    return [line.removeprefix("start ") for line in calls(host) if line.startswith("start ")]


def outcomes(host: dict[str, Path], night: str = WINTER_NIGHT) -> dict[str, str]:
    """`<night>.completed`: step → "OUTCOME rc=… …s reason"."""
    lines = (host["state"] / f"{night}.completed").read_text(encoding="utf-8").splitlines()
    return {
        line.split()[0]: " ".join(line.split()[1:])
        for line in lines
        if not line.startswith(("cycle ", "verdict "))
    }


def verdict(host: dict[str, Path], night: str = WINTER_NIGHT) -> str:
    text = (host["state"] / f"{night}.completed").read_text(encoding="utf-8")
    return next(line for line in text.splitlines() if line.startswith("verdict "))


def _outcome(host: dict[str, Path], step: str, outcome: str, reason: str = "") -> None:
    (host["fake"] / f"outcome-{step}").write_text(
        json.dumps({"outcome": outcome, "reason": reason, "step": step}, sort_keys=True)
    )


# -- usage ------------------------------------------------------------------------


def test_the_script_explains_itself() -> None:
    result = subprocess.run(  # noqa: S603
        [BASH, str(SCRIPT), "--help"], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0
    assert "Usage:" in result.stdout


def test_an_unknown_argument_stops_the_script(host) -> None:
    result = run(host, "--with-riigkogu")
    assert result.returncode == 64
    assert "unknown argument" in result.stderr
    assert calls(host) == [] and not host["nightly"].exists()


def test_at_is_refused_outside_the_plan(host) -> None:
    result = run(host, "--at", WINTER_MIDNIGHT)
    assert result.returncode == 64
    assert calls(host) == []


# -- summer and winter -----------------------------------------------------------


def _moments() -> list[dt.datetime]:
    """Both daily firings on every day within three days of each change of
    offset in 2026-2030, and on the 1st and 15th of every month."""
    days: set[dt.date] = set()
    for year in range(2026, 2031):
        for month in (3, 10):
            last_sunday = max(
                dt.date(year, month, d)
                for d in range(25, 32)
                if dt.date(year, month, d).weekday() == 6
            )
            days.update(last_sunday + dt.timedelta(days=k) for k in range(-3, 4))
        days.update(dt.date(year, m, d) for m in range(1, 13) for d in (1, 15))
    return [
        dt.datetime.combine(day, dt.time(hour), tzinfo=dt.UTC)
        for day in sorted(days)
        for hour in (21, 22)
    ]


def test_the_tallinn_clock_agrees_with_the_zone_database() -> None:
    """The host has no Tallinn zone; lib.sh's EU rule must equal tzdata's."""
    moments = _moments()
    epochs = " ".join(str(int(m.timestamp())) for m in moments)
    result = subprocess.run(  # noqa: S603
        [
            BASH,
            "-c",
            f'. "$1"; for t in {epochs}; do tallinn_clock "$t"; done',
            "tallinn-clock",
            str(LIB),
        ],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    expected = []
    for moment in moments:
        local = moment.astimezone(TALLINN)
        offset = int(local.utcoffset().total_seconds() // 3600)  # type: ignore[union-attr]
        expected.append(f"{local:%Y-%m-%d %H:%M} +{offset}")
    assert result.stdout.splitlines() == expected


def test_exactly_one_firing_a_night_is_midnight_in_tallinn() -> None:
    by_night: dict[dt.date, list[dt.datetime]] = {}
    for moment in _moments():
        local = moment.astimezone(TALLINN)
        if local.hour == 0:
            by_night.setdefault(local.date(), []).append(moment)
    assert all(len(firings) == 1 for firings in by_night.values())
    assert by_night[dt.date(2026, 3, 29)] == [dt.datetime(2026, 3, 28, 22, tzinfo=dt.UTC)]
    assert by_night[dt.date(2026, 3, 30)] == [dt.datetime(2026, 3, 29, 21, tzinfo=dt.UTC)]
    assert by_night[dt.date(2026, 10, 25)] == [dt.datetime(2026, 10, 24, 21, tzinfo=dt.UTC)]
    assert by_night[dt.date(2026, 10, 26)] == [dt.datetime(2026, 10, 25, 22, tzinfo=dt.UTC)]


@pytest.mark.parametrize(
    ("moment", "decision"),
    [
        (WINTER_MIDNIGHT, "DUE"),
        (WINTER_OTHER, "NOT_DUE NOT_MIDNIGHT_IN_TALLINN"),
        (SUMMER_MIDNIGHT, "DUE"),
        (SUMMER_OTHER, "NOT_DUE NOT_MIDNIGHT_IN_TALLINN"),
        ("2026-03-28T22:00:00Z", "DUE"),  # the night the clocks go forward
        ("2026-03-29T22:00:00Z", "NOT_DUE NOT_MIDNIGHT_IN_TALLINN"),
        ("2026-10-24T22:00:00Z", "NOT_DUE NOT_MIDNIGHT_IN_TALLINN"),  # 01:00 summer time
        ("2026-10-25T21:00:00Z", "NOT_DUE NOT_MIDNIGHT_IN_TALLINN"),  # 23:00 winter time
    ],
)
def test_the_plan_says_which_firing_is_the_night(host, moment, decision) -> None:
    result = run(host, "--plan", "--at", moment)
    assert result.returncode == 0, result.stderr
    assert f"Decision: {decision}" in result.stdout


@pytest.mark.parametrize("moment", [WINTER_OTHER, SUMMER_OTHER])
def test_the_firing_that_is_not_midnight_does_nothing_and_leaves_no_trace(host, moment) -> None:
    result = run(host, now=moment)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls(host) == []
    assert not host["nightly"].exists()
    assert not host["cycle_lock"].exists()


def test_the_summer_firing_runs_the_cycle(host) -> None:
    result = run(host, now=SUMMER_MIDNIGHT)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (host["state"] / "2026-07-02.completed").exists()
    assert started(host)[0] == "lovable "


# -- order and isolation ----------------------------------------------------------


def test_a_night_runs_every_step_in_order_and_records_it(host) -> None:
    result = run(host)
    assert result.returncode == 0, result.stdout + result.stderr
    order = started(host)
    assert order[0] == "lovable ", "the Lovable synchronisation runs first, alone"
    assert calls(host)[1] == "end lovable", "nothing starts before it has ended"
    assert set(order[1:]) == {
        "watch_registers",
        "sweep_registers",
        "watch_government_agenda",
        "fetch_ecb_rates",
        "nightly_maintenance",
        "nightly_read_documents",
        "fetch_survey_stats",
        "run_ai_helpers",
    }
    assert order.index("watch_registers") < order.index("sweep_registers")
    # The AI helpers follow the documents in their lane (ADR 0255 amendment 15.12.2026).
    assert order.index("nightly_read_documents") < order.index("run_ai_helpers")
    steps = outcomes(host)
    assert all(steps[name].startswith("SUCCEEDED") for name in steps if name != "riigikogu")
    assert (
        steps["riigikogu"].startswith("SKIPPED_DELIBERATE")
        and "NOT_INSTALLED" in steps["riigikogu"]
    )
    assert verdict(host) == "verdict ok"
    assert (host["state"] / f"{WINTER_NIGHT}.started").exists()
    # Every step was classified from its record, not from its exit code.
    asked = [line.removeprefix("ask ") for line in calls(host) if line.startswith("ask ")]
    assert sorted(asked) == [
        "ai-helpers",
        "documents",
        "ecb-fx",
        "government-agenda",
        "lovable",
        "maintenance",
        "register-sweep",
        "register-watch",
        "survey-stats",
    ]
    # The commands still write to their own logs, as their cron lines did.
    assert "ran watch_registers" in (host["appdata"] / "register-watch.log").read_text()
    assert "ran sweep_registers" in (host["appdata"] / "register-sweep.log").read_text()
    assert "OUTCOME-JSON" in (host["appdata"] / "government-agenda.log").read_text()
    assert "ran fetch_ecb_rates" in (host["appdata"] / "ecb-fx.log").read_text()
    assert "ran fetch_survey_stats" in (host["appdata"] / "survey-stats.log").read_text()
    assert "ran run_ai_helpers" in (host["appdata"] / "ai-helpers.log").read_text()


def test_a_duplicate_firing_of_the_same_night_runs_nothing(host) -> None:
    assert run(host).returncode == 0
    before = len(calls(host))
    again = run(host)
    assert again.returncode == 0
    assert len(calls(host)) == before, "a second firing of the night refuses (ALREADY_STARTED)"


def test_two_firings_at_once_run_one_cycle(host) -> None:
    (host["fake"] / "block-lovable").write_text("")
    first = start(host)
    _wait_for(host["state"] / f"{WINTER_NIGHT}.started")
    # The marker is there, so a second firing leaves at once; and even one that
    # raced past it would find the cycle lock held by a cycle and leave quietly.
    (host["state"] / f"{WINTER_NIGHT}.started").rename(host["tmp"] / "aside")
    second = run(host)
    (host["tmp"] / "aside").rename(host["state"] / f"{WINTER_NIGHT}.started")
    (host["fake"] / "block-lovable").unlink()
    assert first.wait(timeout=120) == 0
    assert second.returncode == 0
    assert started(host).count("lovable ") == 1
    assert not (host["state"] / f"{WINTER_NIGHT}.refused").exists()


def test_the_agenda_lane_runs_beside_the_registers_lane(host) -> None:
    (host["fake"] / "wait-for-agenda").write_text("")
    result = run(host)
    assert result.returncode == 0, result.stdout + result.stderr
    assert outcomes(host)["register-watch"].startswith("SUCCEEDED")


def test_a_failing_step_does_not_stop_the_independent_ones(host) -> None:
    (host["fake"] / "rc-watch_government_agenda").write_text("1")
    _outcome(host, "government-agenda", "FAILED", "exit 1")
    result = run(host)
    assert result.returncode == 1
    steps = outcomes(host)
    assert steps["government-agenda"].startswith("FAILED") and "rc=1" in steps["government-agenda"]
    assert steps["register-watch"].startswith("SUCCEEDED")
    assert steps["register-sweep"].startswith("SUCCEEDED")
    assert verdict(host) == "verdict problems: government-agenda"


def test_a_failed_ecb_rate_is_its_own_problem_and_stops_nothing_else(host) -> None:
    """ADR 0236 amendment (J-12 option C): the ECB lane is separate and non-fatal."""
    (host["fake"] / "rc-fetch_ecb_rates").write_text("1")
    _outcome(host, "ecb-fx", "FAILED", "ECB source unavailable; nothing stored")
    result = run(host)
    assert result.returncode == 1
    steps = outcomes(host)
    assert steps["ecb-fx"].startswith("FAILED") and "rc=1" in steps["ecb-fx"]
    for name in ("lovable", "register-watch", "register-sweep", "government-agenda"):
        assert steps[name].startswith("SUCCEEDED"), name
    assert verdict(host) == "verdict problems: ecb-fx"
    # The command's own machine line is handed to the verdict, as the agenda's is.
    ask = next(
        line
        for line in (host["fake"] / "asks").read_text(encoding="utf-8").splitlines()
        if line.startswith("ecb-fx ")
    )
    assert "--rc 1" in ask


def test_a_slow_ecb_rate_does_not_hold_up_the_other_lanes(host) -> None:
    (host["fake"] / "block-fetch_ecb_rates").write_text("")
    cycle = start(host)
    try:
        deadline = time.monotonic() + 60
        while "end sweep_registers" not in calls(host):
            assert time.monotonic() < deadline, "the registers lane waited for the ECB step"
            time.sleep(0.1)
        assert "end fetch_ecb_rates" not in calls(host)
    finally:
        (host["fake"] / "block-fetch_ecb_rates").unlink(missing_ok=True)
    assert cycle.wait(timeout=120) == 0
    assert outcomes(host)["ecb-fx"].startswith("SUCCEEDED")


def test_source_errors_with_exit_zero_are_partial_not_success(host) -> None:
    _outcome(host, "register-watch", "PARTIAL", "lugemata: Kliimaministeeriumi dokumendiregister")
    result = run(host)
    assert result.returncode == 1
    steps = outcomes(host)
    assert steps["register-watch"].startswith("PARTIAL") and "rc=0" in steps["register-watch"]
    # A watch that finished with some registers unread still lets the sweep run.
    assert steps["register-sweep"].startswith("SUCCEEDED")


def test_a_lovable_exit_zero_without_a_run_is_unexpected(host) -> None:
    _outcome(host, "lovable", "SKIPPED_UNEXPECTED", "no run record")
    result = run(host)
    assert result.returncode == 1
    assert outcomes(host)["lovable"].startswith("SKIPPED_UNEXPECTED")
    assert outcomes(host)["register-watch"].startswith("SUCCEEDED")


def test_an_unanswered_outcome_question_is_a_failure(host) -> None:
    (host["fake"] / "no-outcome").write_text("")
    result = run(host)
    assert result.returncode == 1
    assert "OUTCOME_UNKNOWN" in outcomes(host)["register-watch"]


def test_a_failed_lovable_night_still_lets_the_monitoring_run(host) -> None:
    (host["fake"] / "rc-lovable").write_text("1")
    _outcome(host, "lovable", "FAILED", "exit 1")
    result = run(host)
    assert result.returncode == 1
    steps = outcomes(host)
    assert steps["lovable"].startswith("FAILED")
    for name in ("register-watch", "register-sweep", "government-agenda"):
        assert steps[name].startswith("SUCCEEDED"), name


def test_a_failed_watch_skips_the_sweep_and_says_why(host) -> None:
    (host["fake"] / "rc-watch_registers").write_text("1")
    _outcome(host, "register-watch", "FAILED", "exit 1")
    result = run(host)
    assert result.returncode == 1
    steps = outcomes(host)
    assert steps["register-sweep"].startswith("SKIPPED_UNEXPECTED")
    assert "NEEDS register-watch, which was FAILED" in steps["register-sweep"]
    assert "sweep_registers" not in started(host)
    assert steps["government-agenda"].startswith("SUCCEEDED")


def test_a_watch_off_on_purpose_skips_the_sweep_on_purpose(host) -> None:
    _outcome(host, "register-watch", "SKIPPED_DELIBERATE", "reading is off")
    result = run(host)
    assert result.returncode == 0
    assert outcomes(host)["register-sweep"].startswith("SKIPPED_DELIBERATE")


def test_the_riigikogu_step_runs_between_the_watch_and_the_sweep_when_asked(host) -> None:
    result = run(host, "--with-riigikogu")
    assert result.returncode == 0, result.stdout + result.stderr
    order = started(host)
    assert order.index("watch_registers") < order.index("watch_riigikogu")
    assert order.index("watch_riigikogu") < order.index("sweep_registers")


def test_a_failed_riigikogu_step_does_not_skip_the_sweep(host) -> None:
    (host["fake"] / "rc-watch_riigikogu").write_text("1")
    _outcome(host, "riigikogu", "FAILED", "exit 1")
    result = run(host, "--with-riigikogu")
    assert result.returncode == 1
    assert outcomes(host)["register-sweep"].startswith("SUCCEEDED")


# -- interrupted cycles ------------------------------------------------------------


def test_a_lane_that_dies_mid_step_is_interrupted_never_a_success(host) -> None:
    (host["fake"] / "kill-lane-watch_registers").write_text("")
    result = run(host)
    assert result.returncode == 1
    steps = outcomes(host)
    for name in ("register-watch", "riigikogu", "register-sweep"):
        assert steps[name].startswith("INTERRUPTED"), name
    assert steps["government-agenda"].startswith("SUCCEEDED")
    assert "register-watch" in verdict(host)


def test_a_night_that_started_and_never_completed_is_never_rerun(host) -> None:
    """The cycle died with the host: D.started and part of D.outcomes, no D.completed.
    Neither firing of that night, nor a later cron start, re-runs it over its
    partial writes; recovery is a person's --manual run."""
    host["state"].mkdir(parents=True)
    (host["state"] / f"{WINTER_NIGHT}.started").write_text("started=x pid=999999\n")
    (host["state"] / f"{WINTER_NIGHT}.outcomes").write_text("lovable SUCCEEDED rc=0 5s -\n")
    for moment in (WINTER_MIDNIGHT, "2026-01-14T22:30:00Z"):
        assert run(host, now=moment).returncode == 0
    assert calls(host) == []
    assert not (host["state"] / f"{WINTER_NIGHT}.completed").exists()


def test_a_manual_recovery_records_the_night_as_recovered(host) -> None:
    (host["state"]).mkdir(parents=True)
    (host["state"] / f"{WINTER_NIGHT}.started").write_text("started=x pid=1\n")
    result = run(host, "--manual", now="2026-01-15T06:00:00Z")
    assert result.returncode == 0, result.stdout + result.stderr
    assert started(host)[0] == "lovable --manual"
    asks = (host["fake"] / "asks").read_text(encoding="utf-8").splitlines()
    lovable = [line for line in asks if line.startswith("lovable ")]
    assert lovable and all(line.endswith("--manual") for line in lovable), lovable
    assert not [line for line in asks if not line.startswith("lovable ") and "--manual" in line]
    recovered = (host["state"] / f"{WINTER_NIGHT}.recovered").read_text(encoding="utf-8")
    assert "verdict ok" in recovered


# -- locks: deployments, the runner, the release lock -------------------------------


def test_a_release_cannot_start_while_the_cycle_runs_even_when_it_overruns(host) -> None:
    (host["fake"] / "block-watch_registers").write_text("")
    cycle = start(host)
    _wait_for(host["state"] / f"{WINTER_NIGHT}.started")
    # Long past the nominal window: the cycle still holds its lock.
    release = release_takes_the_cycle_lock(host)
    out, _ = release.communicate(timeout=60)
    assert release.returncode == 1, out
    assert "owner=nightly-cycle" in out
    (host["fake"] / "block-watch_registers").unlink()
    assert cycle.wait(timeout=120) == 0
    # Once the cycle has ended, the same release takes the lock.
    later = release_takes_the_cycle_lock(host)
    out, _ = later.communicate(timeout=60)
    assert later.returncode == 0, out


def test_the_cycle_refuses_to_start_under_a_release(host) -> None:
    hold = host["tmp"] / "release-running"
    hold.write_text("")
    release = release_takes_the_cycle_lock(host, hold_until=hold)
    _wait_for(host["cycle_lock"])
    deadline = time.monotonic() + 30
    while "release-d2" not in host["cycle_lock"].read_text(encoding="utf-8"):
        assert time.monotonic() < deadline
        time.sleep(0.1)
    result = run(host)
    hold.unlink()
    release.communicate(timeout=60)
    assert result.returncode == 1
    assert calls(host) == [], "nothing runs under a release"
    refused = (host["state"] / f"{WINTER_NIGHT}.refused").read_text(encoding="utf-8")
    assert "release-d2" in refused
    assert not (host["state"] / f"{WINTER_NIGHT}.started").exists()


def test_a_held_release_lock_skips_the_steps_by_its_holder(host) -> None:
    host["lock"].mkdir()
    (host["lock"] / "owner").write_text("owner=release-d2 pid=1 2026-01-14T21:59:00Z\n")
    result = run(host)
    assert result.returncode == 1
    assert started(host) == [], "nothing runs under a release"
    steps = outcomes(host)
    assert steps["lovable"].startswith("SKIPPED_UNEXPECTED")
    assert "HOST_LOCK held after 2s by: owner=release-d2" in steps["lovable"]
    assert "HOST_LOCK" in steps["register-watch"] and "HOST_LOCK" in steps["government-agenda"]
    assert host["lock"].exists(), "the release's lock is never touched"


def test_a_release_kits_file_lock_holds_the_steps_too(host) -> None:
    """A release kit writes the host lock as a plain file (noclobber), not lib.sh's
    directory; the cycle waited only on a directory and walked past it."""
    host["lock"].write_text("owner=r93-d2@host kit=r93 token=abc\n", encoding="utf-8")
    result = run(host)
    assert result.returncode == 1
    assert started(host) == [], "nothing runs under a release"
    steps = outcomes(host)
    assert "HOST_LOCK held after 2s by: owner=r93-d2@host" in steps["lovable"]
    assert host["lock"].is_file(), "the release's lock is never touched"


# -- OPS-07 (audit r99): a host lock left by a killed backup or sync ------------------
#
# lib.sh `host_lock_is_stale` proves a lock stale only when its owner was a backup or
# a Lovable sync, that pid is gone AND the lock is older than
# JURISTID_STALE_LOCK_MINUTES (30). The cycle used to look only at whether the lock
# existed, so a killed backup skipped every step of the night and the lock stayed.

DEAD_PID = "999999"


def _aged_lock(host: dict[str, Path], owner_line: str | None, minutes: float = 60) -> None:
    """A lib.sh directory lock, `minutes` old; no owner file when `owner_line` is None."""
    host["lock"].mkdir()
    if owner_line is not None:
        (host["lock"] / "owner").write_text(owner_line, encoding="utf-8")
    then = time.time() - minutes * 60
    os.utime(host["lock"], (then, then))


def cycle_log(host: dict[str, Path]) -> str:
    return "".join(p.read_text(encoding="utf-8") for p in (host["nightly"] / "logs").glob("*.log"))


# A Lovable sync that takes the host lock as the real one does (`mkdir`, an owner
# line, removed at the end) and says whether it got it.
FAKE_SYNC_TAKING_THE_HOST_LOCK = r"""#!/usr/bin/env bash
if ! mkdir "$JURISTID_HOST_LOCK" 2>/dev/null; then
  echo "sync refused host lock $(cat "$JURISTID_HOST_LOCK/owner" 2>/dev/null)" >> "$FAKE_DIR/calls"
  exit 0
fi
echo "owner=lovable-sync pid=$$ x" > "$JURISTID_HOST_LOCK/owner"
echo "start lovable $*" >> "$FAKE_DIR/calls"
echo "sync holds $(cat "$JURISTID_HOST_LOCK/owner")" >> "$FAKE_DIR/calls"
for _ in $(seq 1 600); do [ -e "$FAKE_DIR/block-lovable" ] || break; sleep 0.05; done
echo "end lovable" >> "$FAKE_DIR/calls"
rm -rf "$JURISTID_HOST_LOCK"
exit 0
"""


@pytest.mark.parametrize("owner", ["backup", "lovable-sync"])
def test_a_provably_stale_host_lock_is_taken_over_and_the_night_runs(host, owner) -> None:
    """OPS-07: a killed backup's (or an interrupted sync's) lock — its pid gone, an
    hour old — no longer costs the night: the cycle takes it over, logs whose it was,
    and every step runs."""
    _aged_lock(host, f"owner={owner} pid={DEAD_PID} 2026-01-14T20:45:00Z\n")
    result = run(host)
    assert result.returncode == 0, result.stdout + result.stderr
    steps = outcomes(host)
    assert all(steps[name].startswith("SUCCEEDED") for name in steps if name != "riigikogu")
    # Every command of the night, the ECB rates (#779) included.
    assert set(started(host)) == {
        "lovable ",
        "watch_registers",
        "sweep_registers",
        "watch_government_agenda",
        "fetch_ecb_rates",
        "nightly_maintenance",
        "nightly_read_documents",
        "fetch_survey_stats",
        "run_ai_helpers",
    }
    assert verdict(host) == "verdict ok"
    assert not host["lock"].exists(), "the stale lock is gone, not left for the next night"
    assert _lock_names(host) == [], "nothing is left aside, beside the lock or in it"
    log = cycle_log(host)
    assert (
        f"STALE host lock taken over (owner={owner} pid={DEAD_PID} 2026-01-14T20:45:00Z; "
        "pid gone, older than 30 min)" in log
    )
    assert log.count("STALE host lock taken over") == 1, "taken over once, not per step"


def test_after_a_takeover_the_sync_takes_the_host_lock_afresh(host) -> None:
    """The cycle never holds the host lock itself: after the takeover the step that
    needs the lock takes it in its own name, and a backup afterwards takes it too."""
    _executable(
        host["appdata"] / "repo" / "scripts" / "deploy" / "juristid-lovable-sync.sh",
        FAKE_SYNC_TAKING_THE_HOST_LOCK,
    )
    _aged_lock(host, f"owner=backup pid={DEAD_PID} 2026-01-14T20:45:00Z\n")
    result = run(host)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "sync holds owner=lovable-sync" in "\n".join(calls(host))
    assert not any(line.startswith("sync refused") for line in calls(host))
    assert outcomes(host)["lovable"].startswith("SUCCEEDED")
    assert not host["lock"].exists()
    backup = subprocess.run(  # noqa: S603 - a fixed interpreter and lib.sh
        [BASH, "-c", f'. "{LIB.as_posix()}"; take_host_lock backup && host_lock_owner'],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        env=_env(host, WINTER_MIDNIGHT),
    )
    assert backup.returncode == 0, backup.stderr
    assert backup.stdout.startswith("owner=backup pid=")


def test_a_live_holders_old_lock_is_never_taken_over(host) -> None:
    """A backup whose process is alive holds its lock however old it is: a shell that
    writes its own pid and keeps running stands for the live backup."""
    host["lock"].mkdir()
    owner = host["lock"] / "owner"
    alive = subprocess.Popen(  # noqa: S603 - a fixed interpreter and an inline script
        [
            BASH,
            "-c",
            f'echo "owner=backup pid=$$ 2026-01-14T20:45:00Z" > "{owner.as_posix()}"; sleep 60',
        ],
    )
    try:
        _wait_for(owner)
        while not owner.read_text(encoding="utf-8").strip():
            time.sleep(0.05)
        hour_ago = time.time() - 3600
        os.utime(host["lock"], (hour_ago, hour_ago))
        result = run(host)
    finally:
        alive.kill()
        alive.wait(timeout=30)
    assert result.returncode == 1
    assert started(host) == [], "nothing runs beside a live backup"
    steps = outcomes(host)
    assert steps["lovable"].startswith("SKIPPED_UNEXPECTED")
    assert "HOST_LOCK held after 2s by: owner=backup" in steps["lovable"]
    assert host["lock"].is_dir() and "owner=backup" in owner.read_text(encoding="utf-8")
    assert "STALE" not in cycle_log(host)


def test_a_dead_backups_lock_younger_than_the_threshold_is_not_taken_over(host) -> None:
    """A gone pid alone is no proof: the age threshold has to have passed too."""
    _aged_lock(host, f"owner=backup pid={DEAD_PID} 2026-01-14T21:55:00Z\n", minutes=5)
    result = run(host)
    assert result.returncode == 1
    assert started(host) == []
    assert "HOST_LOCK held after 2s by: owner=backup" in outcomes(host)["lovable"]
    assert host["lock"].is_dir()
    assert "STALE" not in cycle_log(host)


@pytest.mark.parametrize("owner", ["release-d1", "release-d2", "restore", "r93-d2@host"])
def test_a_release_or_restore_lock_is_never_stale_however_dead_and_old(host, owner) -> None:
    """A release's (d1/d2) or a restore's lock is left on purpose for a person: its
    pid gone and a day old, it still holds every step and is never touched."""
    _aged_lock(host, f"owner={owner} pid={DEAD_PID} 2026-01-13T20:45:00Z\n", minutes=24 * 60)
    result = run(host)
    assert result.returncode == 1
    assert started(host) == []
    assert f"HOST_LOCK held after 2s by: owner={owner}" in outcomes(host)["lovable"]
    assert (host["lock"] / "owner").read_text(encoding="utf-8").startswith(f"owner={owner}")
    assert "STALE" not in cycle_log(host)


def test_an_old_kit_file_lock_is_never_stale(host) -> None:
    """A release kit's plain-file lock (noclobber) is not lib.sh's directory lock:
    however old, and naming a backup with a gone pid, it holds and is never touched."""
    host["lock"].write_text(f"owner=backup pid={DEAD_PID} kit=r93\n", encoding="utf-8")
    day_ago = time.time() - 24 * 3600
    os.utime(host["lock"], (day_ago, day_ago))
    result = run(host)
    assert result.returncode == 1
    assert started(host) == []
    assert "HOST_LOCK held after 2s by: owner=backup" in outcomes(host)["lovable"]
    assert host["lock"].is_file()
    assert "STALE" not in cycle_log(host)


def test_a_lock_whose_taker_was_interrupted_before_naming_itself_holds(host) -> None:
    """A taker killed between `mkdir` and its owner line leaves a nameless lock: no
    owner, no pid, so no proof — it holds, as before, for a person to settle."""
    _aged_lock(host, None)
    result = run(host)
    assert result.returncode == 1
    assert started(host) == []
    assert "HOST_LOCK held after 2s by: unknown" in outcomes(host)["lovable"]
    assert host["lock"].is_dir()
    assert "STALE" not in cycle_log(host)


def test_a_stale_host_lock_under_a_release_holding_the_cycle_lock_is_untouched(host) -> None:
    """Lock order: the cycle lock first. A release holds it, so the cycle refuses
    before it looks at the host lock — even a stale one stays for the release."""
    _aged_lock(host, f"owner=backup pid={DEAD_PID} 2026-01-14T20:45:00Z\n")
    hold = host["tmp"] / "release-running"
    hold.write_text("")
    release = release_takes_the_cycle_lock(host, hold_until=hold)
    _wait_for(host["cycle_lock"])
    deadline = time.monotonic() + 30
    while "release-d2" not in host["cycle_lock"].read_text(encoding="utf-8"):
        assert time.monotonic() < deadline
        time.sleep(0.1)
    result = run(host)
    hold.unlink()
    release.communicate(timeout=60)
    assert result.returncode == 1
    assert calls(host) == []
    assert "release-d2" in (host["state"] / f"{WINTER_NIGHT}.refused").read_text(encoding="utf-8")
    assert (host["lock"] / "owner").read_text(encoding="utf-8").startswith("owner=backup")


def test_two_firings_at_once_take_a_stale_lock_over_once(host) -> None:
    """A second firing while the first runs leaves at once (the cycle lock): the
    takeover happens once, by the cycle that owns the night."""
    _aged_lock(host, f"owner=backup pid={DEAD_PID} 2026-01-14T20:45:00Z\n")
    (host["fake"] / "block-lovable").write_text("")
    first = start(host)
    _wait_for(host["state"] / f"{WINTER_NIGHT}.started")
    (host["state"] / f"{WINTER_NIGHT}.started").rename(host["tmp"] / "aside")
    second = run(host)
    (host["tmp"] / "aside").rename(host["state"] / f"{WINTER_NIGHT}.started")
    (host["fake"] / "block-lovable").unlink()
    assert first.wait(timeout=120) == 0
    assert second.returncode == 0
    assert started(host).count("lovable ") == 1
    assert cycle_log(host).count("STALE host lock taken over") == 1
    assert not (host["state"] / f"{WINTER_NIGHT}.refused").exists()


def test_the_plan_names_the_host_lock_state_and_touches_nothing(host) -> None:
    """The kit's after-install check: `--plan` says whether the host lock is free,
    held or provably stale — and, read-only, never takes a stale lock over."""
    assert "Host lock: free" in run(host, "--plan").stdout
    _aged_lock(host, f"owner=backup pid={DEAD_PID} 2026-01-14T20:45:00Z\n")
    before = _tree(host["tmp"])
    out = run(host, "--plan").stdout
    assert f"Host lock: STALE (owner=backup pid={DEAD_PID}" in out
    assert "the cycle would take it over" in out
    assert _tree(host["tmp"]) == before
    (host["lock"] / "owner").write_text(f"owner=release-d2 pid={DEAD_PID} x\n", encoding="utf-8")
    out = run(host, "--plan").stdout
    assert f"Host lock: HELD (owner=release-d2 pid={DEAD_PID} x)" in out
    assert host["lock"].is_dir()


# -- OPS-07, owner review of #764: the takeover window ------------------------------
#
# The race the owner found: the takeover proved the lock stale and then renamed the
# lock DIRECTORY. A standalone backup or a Lovable sync does not hold the cycle's
# flock, so between the last proof and the rename it could take the stale lock over
# (or find it removed) and hold a live lock of its own — which the rename then moved
# away. Two firings of the cycle are no test of this: the cycle lock serializes them.
#
# The window is made deterministic with a `mv` on PATH: the first rename that names
# the host lock pauses, runs `$FAKE_DIR/racer` — a real competing taker, which takes
# the lock and keeps holding it — and only then renames for real. Every later `mv`
# (the racer's own included) is the real one at once.

FAKE_MV = r"""#!/usr/bin/env bash
case " $* " in
  *"$JURISTID_HOST_LOCK"*)
    if "$REAL_MV" "$FAKE_DIR/race-armed" "$FAKE_DIR/race-fired" 2>/dev/null; then
      echo "paused before: mv $*" >> "$FAKE_DIR/race-log"
      bash "$FAKE_DIR/racer" </dev/null >>"$FAKE_DIR/race-log" 2>&1
    fi ;;
esac
exec "$REAL_MV" "$@"
"""
# `ln` that fails while $FAKE_DIR/ln-fails exists: the owner file cannot be put back.
FAKE_LN = r"""#!/usr/bin/env bash
[ -e "$FAKE_DIR/ln-fails" ] && exit 1
exec "$REAL_LN" "$@"
"""


def _arm_race(host: dict[str, Path], racer: str) -> None:
    _executable(host["bin"] / "mv", FAKE_MV)
    _executable(host["bin"] / "ln", FAKE_LN)
    _executable(host["fake"] / "racer", racer)
    (host["fake"] / "race-armed").write_text("", encoding="utf-8")


# The racer's taker runs in the background with no descriptor of the cycle's (a
# command substitution's pipe would make the cycle wait for it), takes the host
# lock through lib.sh `take_host_lock OWNER` — exactly what juristid-backup.sh and
# juristid-restore.sh do — and holds it while $FAKE_DIR/hold-live exists.
def _live_taker(owner: str) -> str:
    return (
        'for fd in 3 4 5 6 7 8 9; do eval "exec $fd>&-"; done\n'
        f'bash -c \'. "{LIB.as_posix()}"; '
        f"if take_host_lock {owner}; then "
        'cp "$JURISTID_HOST_LOCK/owner" "$FAKE_DIR/live-owner"; '
        'while [ -e "$FAKE_DIR/hold-live" ]; do sleep 0.05; done; release_host_lock; '
        'else echo refused > "$FAKE_DIR/live-refused"; fi; : > "$FAKE_DIR/live-done"\' '
        '</dev/null >>"$FAKE_DIR/live.out" 2>&1 &\n'
        "for _ in $(seq 1 400); do\n"
        '  { [ -e "$FAKE_DIR/live-owner" ] || [ -e "$FAKE_DIR/live-refused" ]; } && break\n'
        "  sleep 0.05\n"
        "done\n"
    )


def _let_the_live_holder_go(host: dict[str, Path]) -> None:
    (host["fake"] / "hold-live").unlink(missing_ok=True)
    if (host["fake"] / "live.out").exists():
        _wait_for(host["fake"] / "live-done")


def _lock_names(host: dict[str, Path]) -> list[str]:
    """Every name beside the lock that starts like it, and every name inside it."""
    beside = sorted(p.name for p in host["tmp"].iterdir() if p.name.startswith("host-lock"))
    inside = sorted(p.name for p in host["lock"].iterdir()) if host["lock"].is_dir() else []
    return beside + [f"host-lock/{name}" for name in inside]


@pytest.mark.parametrize("live_owner", ["backup", "restore"])
def test_a_live_lock_taken_in_the_takeover_window_is_never_moved(host, live_owner) -> None:
    """Owner review of #764: the cycle has proved the lock stale and is paused just
    before its rename. A standalone backup (or a restore) takes the stale lock over
    in that window and holds it, alive. #764 then moved that LIVE lock away and ran
    the night beside the backup. Now the claim sees the owner file is not the one it
    proved stale, puts it back, and the night waits for the holder as for any other."""
    _aged_lock(host, f"owner=backup pid={DEAD_PID} 2026-01-14T20:45:00Z\n")
    (host["fake"] / "hold-live").write_text("", encoding="utf-8")
    _arm_race(host, _live_taker(live_owner))
    try:
        result = run(host)
        assert (host["fake"] / "race-fired").exists(), "the takeover paused before its rename"
        live = (host["fake"] / "live-owner").read_text(encoding="utf-8")
        assert live.startswith(f"owner={live_owner} pid=")
        assert (host["lock"] / "owner").read_text(encoding="utf-8") == live, (
            "the live holder's lock is where it left it, in its name"
        )
        assert _lock_names(host) == ["host-lock", "host-lock/owner"], "nothing moved aside"
    finally:
        _let_the_live_holder_go(host)
    assert "took over a stale host lock (owner=backup pid=999999" in (
        host["fake"] / "live.out"
    ).read_text(encoding="utf-8")
    assert result.returncode == 1
    assert started(host) == [], "nothing runs beside the live holder"
    assert f"HOST_LOCK held after 2s by: owner={live_owner} pid=" in outcomes(host)["lovable"]
    log = cycle_log(host)
    assert "STALE host lock taken over" not in log
    assert (
        "host lock changed hands while it was being taken over; left to its holder "
        f"(owner={live_owner} pid="
    ) in log
    assert log.count("changed hands") == 1
    assert not host["lock"].exists(), "the holder released its own lock at its end"


def test_a_lock_removed_and_retaken_by_a_plain_mkdir_in_the_window_is_never_moved(host) -> None:
    """The sync takes the lock with a bare `mkdir` (it never takes one over): the
    stale lock is gone — a backup took it over and finished — and a sync holds a
    fresh one when the paused takeover goes on. It is left to the sync."""
    _aged_lock(host, f"owner=backup pid={DEAD_PID} 2026-01-14T20:45:00Z\n")
    (host["fake"] / "hold-live").write_text("", encoding="utf-8")
    racer = (
        f"bash -c '. \"{LIB.as_posix()}\"; take_host_lock backup && release_host_lock' "
        '>> "$FAKE_DIR/backup.out" 2>&1\n'
        'for fd in 3 4 5 6 7 8 9; do eval "exec $fd>&-"; done\n'
        'bash -c \'mkdir "$JURISTID_HOST_LOCK" || exit 1; '
        'echo "owner=lovable-sync pid=$$ $(date -u +%FT%TZ)" > "$JURISTID_HOST_LOCK/owner"; '
        'cp "$JURISTID_HOST_LOCK/owner" "$FAKE_DIR/live-owner"; '
        'while [ -e "$FAKE_DIR/hold-live" ]; do sleep 0.05; done; '
        'rm -rf "$JURISTID_HOST_LOCK"; : > "$FAKE_DIR/live-done"\' '
        '</dev/null >>"$FAKE_DIR/live.out" 2>&1 &\n'
        'for _ in $(seq 1 400); do [ -e "$FAKE_DIR/live-owner" ] && break; sleep 0.05; done\n'
    )
    _arm_race(host, racer)
    try:
        result = run(host)
        live = (host["fake"] / "live-owner").read_text(encoding="utf-8")
        assert (host["lock"] / "owner").read_text(encoding="utf-8") == live
        assert _lock_names(host) == ["host-lock", "host-lock/owner"]
    finally:
        _let_the_live_holder_go(host)
    assert "took over a stale host lock" in (host["fake"] / "backup.out").read_text(
        encoding="utf-8"
    )
    assert result.returncode == 1
    assert started(host) == []
    assert "HOST_LOCK held after 2s by: owner=lovable-sync pid=" in outcomes(host)["lovable"]
    assert "left to its holder (owner=lovable-sync pid=" in cycle_log(host)
    assert "STALE host lock taken over" not in cycle_log(host)


def test_a_backup_and_the_cycle_taking_the_same_stale_lock_over_one_wins(host) -> None:
    """Two different takers at once: a standalone backup has proved the lock stale
    and is paused before its claim; the cycle takes the same lock over, and its sync
    takes the host lock in its own name and holds it. The backup then finds the
    owner file is not the one it proved stale, puts it back and refuses — it never
    takes the sync's lock, and there is never a second holder."""
    _executable(
        host["appdata"] / "repo" / "scripts" / "deploy" / "juristid-lovable-sync.sh",
        FAKE_SYNC_TAKING_THE_HOST_LOCK,
    )
    _aged_lock(host, f"owner=backup pid={DEAD_PID} 2026-01-14T20:45:00Z\n")
    (host["fake"] / "block-lovable").write_text("", encoding="utf-8")
    cycle_out = host["tmp"] / "cycle.out"
    racer = (
        'for fd in 3 4 5 6 7 8 9; do eval "exec $fd>&-"; done\n'
        f'bash "{SCRIPT.as_posix()}" </dev/null >"{cycle_out.as_posix()}" 2>&1 &\n'
        "for _ in $(seq 1 600); do\n"
        '  grep -q "^sync holds" "$FAKE_DIR/calls" 2>/dev/null && break; sleep 0.05\n'
        "done\n"
    )
    _arm_race(host, racer)
    try:
        backup = subprocess.run(  # noqa: S603 - a fixed interpreter and lib.sh
            [BASH, "-c", f'. "{LIB.as_posix()}"; take_host_lock backup; echo "rc=$?"'],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
            env=_env(host, WINTER_MIDNIGHT),
        )
        assert (host["fake"] / "race-fired").exists()
        assert "rc=1" in backup.stdout, backup.stdout + backup.stderr
        assert (
            "the host lock changed hands while it was being taken over; left to its holder "
            "(owner=lovable-sync pid="
        ) in backup.stdout
        assert "took over a stale host lock" not in backup.stdout
        holds = next(line for line in calls(host) if line.startswith("sync holds "))
        assert (host["lock"] / "owner").read_text(encoding="utf-8").strip() == holds.removeprefix(
            "sync holds "
        ), "the sync still holds its lock, in its name"
        assert _lock_names(host) == ["host-lock", "host-lock/owner"]
    finally:
        (host["fake"] / "block-lovable").unlink(missing_ok=True)
    deadline = time.monotonic() + 120
    while not (host["state"] / f"{WINTER_NIGHT}.completed").exists() or "verdict " not in (
        host["state"] / f"{WINTER_NIGHT}.completed"
    ).read_text(encoding="utf-8"):
        assert time.monotonic() < deadline, cycle_out.read_text(encoding="utf-8")
        time.sleep(0.1)
    assert outcomes(host)["lovable"].startswith("SUCCEEDED")
    assert cycle_log(host).count("STALE host lock taken over") == 1
    assert not host["lock"].exists()


def test_an_owner_file_that_cannot_be_put_back_is_left_beside_never_removed(host) -> None:
    """The last resort: the claim moved a live holder's owner file and cannot link it
    back. It is reported and left inside the lock — the lock stays held (nameless,
    so never stale) for a person to settle; nothing is removed."""
    _aged_lock(host, f"owner=backup pid={DEAD_PID} 2026-01-14T20:45:00Z\n")
    (host["fake"] / "hold-live").write_text("", encoding="utf-8")
    (host["fake"] / "ln-fails").write_text("", encoding="utf-8")
    _arm_race(host, _live_taker("backup"))
    try:
        result = run(host)
        live = (host["fake"] / "live-owner").read_text(encoding="utf-8")
        assert host["lock"].is_dir(), "the live holder's lock is never removed"
        aside = [p for p in host["lock"].iterdir() if p.name.startswith("owner.claim.")]
        assert len(aside) == 1 and aside[0].read_text(encoding="utf-8") == live
    finally:
        _let_the_live_holder_go(host)
    assert result.returncode == 1
    assert started(host) == []
    assert "HOST_LOCK held after 2s by: unknown" in outcomes(host)["lovable"]
    log = cycle_log(host)
    assert "WARN host lock changed hands while it was being taken over; its owner file" in log
    assert "a person must settle it" in log
    assert "STALE host lock taken over" not in log


def test_a_paused_takeover_of_a_lock_nobody_touched_still_takes_it_over(host) -> None:
    """The pause alone changes nothing: with no competing taker in the window the
    stale lock is taken over as before, once, and the night runs."""
    _aged_lock(host, f"owner=lovable-sync pid={DEAD_PID} 2026-01-14T20:45:00Z\n")
    _arm_race(host, ":\n")
    result = run(host)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (host["fake"] / "race-fired").exists()
    assert verdict(host) == "verdict ok"
    assert cycle_log(host).count("STALE host lock taken over (owner=lovable-sync") == 1
    assert not host["lock"].exists()
    assert _lock_names(host) == []


def test_an_on_demand_run_finishes_before_the_night_sync_starts(host) -> None:
    """An administrator's request is being served by the 5-minute processor when the
    night begins: the cycle waits for the runner's lock, so the two never overlap."""
    sync_lock = host["tmp"] / "sync.lock"
    hold = host["tmp"] / "on-demand-running"
    hold.write_text("")
    on_demand = subprocess.Popen(  # noqa: S603 - the processor holds the runner's lock
        [
            BASH,
            "-c",
            f'exec 9<>"{sync_lock.as_posix()}"; flock -n 9 || exit 1; '
            f'echo "start on-demand" >> "$FAKE_DIR/calls"; '
            f'while [ -e "{hold.as_posix()}" ]; do sleep 0.1; done; '
            f'echo "end on-demand" >> "$FAKE_DIR/calls"',
        ],
        env=_env(host, WINTER_MIDNIGHT),
    )
    _wait_for(Path(str(sync_lock) + ".held"))

    def finish() -> None:
        hold.unlink()
        on_demand.wait(timeout=30)  # reaped: its lock is free, as the kernel's would be

    threading.Timer(1.0, finish).start()
    result = run(host, JURISTID_NIGHTLY_LOCK_WAIT_SECONDS="20")
    on_demand.wait(timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    sequence = calls(host)
    assert sequence.index("end on-demand") < sequence.index("start lovable ")


def test_an_on_demand_run_that_outlasts_the_wait_skips_only_the_sync(host) -> None:
    sync_lock = host["tmp"] / "sync.lock"
    hold = host["tmp"] / "on-demand-running"
    hold.write_text("")
    on_demand = subprocess.Popen(  # noqa: S603
        [
            BASH,
            "-c",
            f'exec 9<>"{sync_lock.as_posix()}"; flock -n 9 || exit 1; '
            f'while [ -e "{hold.as_posix()}" ]; do sleep 0.1; done',
        ],
        env=_env(host, WINTER_MIDNIGHT),
    )
    _wait_for(Path(str(sync_lock) + ".held"))
    result = run(host)
    hold.unlink()
    on_demand.wait(timeout=30)
    assert result.returncode == 1
    steps = outcomes(host)
    assert steps["lovable"].startswith("SKIPPED_UNEXPECTED") and "SYNC_BUSY" in steps["lovable"]
    assert "lovable " not in started(host)
    assert steps["register-watch"].startswith("SUCCEEDED")


# -- pauses -----------------------------------------------------------------------


def test_the_pause_file_pauses_the_night(host) -> None:
    host["nightly"].mkdir()
    (host["nightly"] / "PAUSED").write_text("")
    result = run(host)
    assert result.returncode == 0
    assert calls(host) == []
    assert (host["state"] / f"{WINTER_NIGHT}.completed").read_text().startswith("paused ")


def test_a_step_pause_and_the_lovable_pause_are_deliberate(host) -> None:
    host["nightly"].mkdir()
    (host["nightly"] / "PAUSED-government-agenda").write_text("")
    (host["appdata"] / "l100" / "sync").mkdir(parents=True)
    (host["appdata"] / "l100" / "sync" / "PAUSED").write_text("")
    result = run(host)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "watch_government_agenda" not in started(host)
    assert "lovable " not in started(host)
    steps = outcomes(host)
    assert steps["government-agenda"].startswith("SKIPPED_DELIBERATE")
    assert steps["lovable"].startswith("SKIPPED_DELIBERATE")
    assert verdict(host) == "verdict ok"


# -- the plan ---------------------------------------------------------------------


def _tree(path: Path) -> set[str]:
    return {str(p.relative_to(path)) for p in path.rglob("*")}


def test_the_plan_writes_nothing_and_runs_nothing(host) -> None:
    before = _tree(host["tmp"])
    result = run(host, "--plan", "--with-riigikogu")
    assert result.returncode == 0, result.stderr
    assert _tree(host["tmp"]) == before, "no log, no lock file, no marker"
    assert calls(host) == []
    names = [line.split()[0] for line in result.stdout.splitlines() if line.startswith("  ")]
    assert names == [
        "lovable",
        "register-watch",
        "riigikogu",
        "register-sweep",
        "government-agenda",
        "ecb-fx",
        "maintenance",
        "documents",
        "survey-stats",
        "ai-helpers",
    ]
    assert "Decision: DUE" in result.stdout
    assert "register-watch.env" in result.stdout and "REGISTER=x" not in result.stdout


def test_the_plan_marks_the_riigikogu_step_left_out_by_default(host) -> None:
    result = run(host, "--plan")
    assert "SKIPPED_DELIBERATE NOT_INSTALLED" in result.stdout


# -- 01:00 Tallinn: the lanes after Lovable (owner, 25.11.2026; ADR 0229 §3) ---------


def _cycle_log(host: dict[str, Path]) -> str:
    logs = sorted((host["appdata"] / "nightly" / "logs").glob("*.log"))
    assert logs, "the cycle wrote its log"
    return logs[-1].read_text(encoding="utf-8")


def _lanes_after(now: str, seconds_from_real_now: float) -> str:
    """JURISTID_NIGHTLY_LANES_AFTER that puts 01:00 at real time + ``seconds``."""
    return str(int(time.time() + seconds_from_real_now) - int(_epoch(now)))


@pytest.mark.parametrize(
    ("midnight", "one_oclock"),
    [
        (WINTER_MIDNIGHT, "2026-01-14T23:00:00Z"),
        (SUMMER_MIDNIGHT, "2026-07-01T22:00:00Z"),
        # The spring night: 00:00 and 01:00 are still UTC+2 (the change is at 03:00).
        ("2026-03-28T22:00:00Z", "2026-03-28T23:00:00Z"),
        # The autumn night: 00:00 and 01:00 are still UTC+3 (the change is at 04:00).
        ("2026-10-24T21:00:00Z", "2026-10-24T22:00:00Z"),
    ],
    ids=["winter", "summer", "spring-change", "autumn-change"],
)
def test_the_lanes_are_not_before_one_oclock_tallinn(host, midnight, one_oclock) -> None:
    result = run(host, now=midnight)
    assert result.returncode == 0, result.stdout + result.stderr
    log = _cycle_log(host)
    assert f"LANES start (not before {one_oclock})" in log
    assert log.index("LANES start") < log.index("STEP register-watch start")
    assert log.index("STEP lovable start") < log.index("LANES start")


def test_lovable_done_before_one_oclock_the_lanes_wait_under_the_cycle_lock(host) -> None:
    began = time.monotonic()
    result = run(host, JURISTID_NIGHTLY_LANES_AFTER=_lanes_after(WINTER_MIDNIGHT, 4))
    assert result.returncode == 0, result.stdout + result.stderr
    assert time.monotonic() - began >= 3, "the lanes waited for 01:00"
    log = _cycle_log(host)
    assert log.index("WAIT the other lanes start at") < log.index("STEP register-watch start")
    assert log.index("WAIT the other lanes start at") < log.index("STEP government-agenda start")
    assert all(
        outcome.startswith("SUCCEEDED")
        for name, outcome in outcomes(host).items()
        if name != "riigikogu"
    )


def test_lovable_still_running_at_one_oclock_is_waited_for_not_raced(host) -> None:
    (host["fake"] / "block-lovable").write_text("")
    threading.Timer(3, lambda: (host["fake"] / "block-lovable").unlink()).start()
    result = run(host, JURISTID_NIGHTLY_LANES_AFTER=_lanes_after(WINTER_MIDNIGHT, 1))
    assert result.returncode == 0, result.stdout + result.stderr
    log = _cycle_log(host)
    assert "WAIT the other lanes" not in log, "01:00 had passed when Lovable ended"
    order = calls(host)
    assert order.index("end lovable") < order.index("start watch_registers")
    assert order.index("end lovable") < order.index("start watch_government_agenda")


def test_a_manual_recovery_does_not_wait_for_one_oclock(host) -> None:
    began = time.monotonic()
    result = run(
        host,
        "--manual",
        now="2026-01-15T06:00:00Z",
        JURISTID_NIGHTLY_LANES_AFTER=_lanes_after(WINTER_MIDNIGHT, 600),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert time.monotonic() - began < 60
    log = _cycle_log(host)
    assert "WAIT the other lanes" not in log and "LANES start" not in log


# -- execution budgets: the work in the container is gone before the lock (ADR 0231) --


def _runs(host: dict[str, Path]) -> dict[str, str]:
    path = host["fake"] / "runs"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return {line.split()[0]: line for line in lines}


def _bounded_calls(host: dict[str, Path]) -> list[str]:
    path = host["fake"] / "bounded"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def start_with(host: dict[str, Path], **extra: str) -> subprocess.Popen:
    return subprocess.Popen(  # noqa: S603
        [BASH, str(SCRIPT)],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**_env(host, WINTER_MIDNIGHT), **extra},
    )


def test_every_container_step_runs_under_its_budget_and_is_checked_gone(host) -> None:
    result = run(host)
    assert result.returncode == 0, result.stdout + result.stderr
    runs = _runs(host)
    budgets = {
        "register-watch": 4080,
        "register-sweep": 2280,
        "government-agenda": 2280,
        "ecb-fx": 480,
        "maintenance": 480,
        "documents": 1800,
        "survey-stats": 1080,
        "ai-helpers": 2400,
    }
    for step, seconds in budgets.items():
        line = runs[step]
        assert f"--step {step} --seconds {seconds} --grace 300 --kill-after 30 --" in line, line
    assert "riigikogu" not in runs, "not installed: never started"
    checked = [line for line in _bounded_calls(host) if line.startswith("status ")]
    for step in budgets:
        assert f"status {step}" in checked, step
    # Every verdict was kept for Haldus too.
    asks = (host["fake"] / "asks").read_text(encoding="utf-8")
    assert asks.count("--record") == 9 and "--night 2026-01-15" in asks


def test_a_step_stopped_at_its_budget_is_classified_with_the_timeout_code(host) -> None:
    (host["fake"] / "rc-watch_registers").write_text("124")
    _outcome(host, "register-watch", "FAILED", "TIMEOUT: stopped at its execution budget")
    result = run(host)
    assert result.returncode == 1
    asks = (host["fake"] / "asks").read_text(encoding="utf-8").splitlines()
    watch = next(line for line in asks if line.startswith("register-watch "))
    assert "--rc 124" in watch
    assert outcomes(host)["register-watch"].startswith("FAILED")
    assert "rc=124" in outcomes(host)["register-watch"]
    # The other lane still ran to its end (one lane failing never stops the other).
    assert outcomes(host)["government-agenda"].startswith("SUCCEEDED")


def test_work_left_running_is_stopped_before_the_lane_goes_on(host) -> None:
    (host["fake"] / "alive-register-watch").write_text("")
    result = run(host)
    assert result.returncode == 0, result.stdout + result.stderr
    bounded = _bounded_calls(host)
    assert bounded.index("status register-watch") < bounded.index("stop register-watch")
    assert not (host["fake"] / "alive-register-watch").exists()
    log = _cycle_log(host)
    assert log.index("STOP register-watch") < log.index("STEP register-sweep start")


def test_work_that_cannot_be_verified_gone_keeps_the_cycle_lock(host) -> None:
    (host["fake"] / "alive-government-agenda").write_text("")
    (host["fake"] / "stuck-government-agenda").write_text("")
    cycle = start_with(host, JURISTID_NIGHTLY_STUCK_RETRY_SECONDS="1")
    stuck = host["state"] / f"{WINTER_NIGHT}.stuck"
    try:
        _wait_for(stuck, 90)
        # While stuck, a release cannot take the cycle lock.
        release = release_takes_the_cycle_lock(host)
        out, _ = release.communicate(timeout=60)
        assert release.returncode != 0, out
        assert cycle.poll() is None, "the cycle does not end while the work may still run"
    finally:
        (host["fake"] / "stuck-government-agenda").unlink()
    cycle.wait(timeout=90)
    assert "cleared" in stuck.read_text(encoding="utf-8")
    assert (host["state"] / f"{WINTER_NIGHT}.completed").exists()


@pytest.mark.skipif(os.name == "nt", reason="a POSIX SIGTERM to bash; Windows terminates outright")
def test_a_cycle_stopped_from_outside_stops_the_steps_first(host) -> None:
    (host["fake"] / "block-watch_registers").write_text("")
    (host["fake"] / "alive-register-watch").write_text("")
    cycle = start_with(host)
    try:
        deadline = time.monotonic() + 60
        while "start watch_registers" not in calls(host):
            assert time.monotonic() < deadline, "the watch never started"
            time.sleep(0.1)
        cycle.terminate()
        cycle.wait(timeout=60)
    finally:
        (host["fake"] / "block-watch_registers").unlink(missing_ok=True)
    assert cycle.returncode == 143
    assert "stop register-watch" in _bounded_calls(host)
    assert not (host["fake"] / "alive-register-watch").exists()


# -- the real thing on Linux: the real flock and the real supervisor ---------------------

# `docker exec [--env-file F] WEB python -m app.core.nightly_bounded ...` runs that
# module here, as the "container"; `manage.py nightly_outcome` answers SUCCEEDED for
# rc 0 and FAILED otherwise; `docker inspect` says the container runs.
LOCAL_DOCKER = r"""#!/usr/bin/env bash
if [ "$1" = inspect ]; then echo true; exit 0; fi
[ "$1" = exec ] || exit 97
shift
while [ "$1" = --env-file ]; do shift 2; done
shift
args=("$@")
rc=0; step=""; outcome=0
for ((j = 0; j < ${#args[@]}; j++)); do
  [ "${args[$j]}" = nightly_outcome ] && outcome=1
  [ "${args[$j]}" = --rc ] && rc="${args[$((j + 1))]}"
  [ "${args[$j]}" = --step ] && step="${args[$((j + 1))]}"
done
if [ "$outcome" = 1 ]; then
  if [ "$rc" = 0 ]; then o=SUCCEEDED; else o=FAILED; fi
  printf 'NIGHTLY-OUTCOME {"outcome": "%s", "reason": "rc %s", "step": "%s"}\n' "$o" "$rc" "$step"
  exit 0
fi
cd "$REPO_ROOT" && exec "$PYTHON" "${args[@]:1}"
"""


FLOCK = shutil.which("flock") or "flock"


@pytest.mark.skipif(
    os.name == "nt" or not shutil.which("flock") or not os.path.isdir("/proc/self"),
    reason="the real flock and process groups: Linux only",
)
def test_real_flock_the_lock_is_held_until_the_steps_work_is_gone(host, tmp_path) -> None:
    """A step outruns its budget. The real supervisor terminates it; the cycle's real
    flock is held throughout and is free only once the step's process is gone."""
    import sys

    real_bin = tmp_path / "realbin"
    _executable(real_bin / "docker", LOCAL_DOCKER)
    marker = tmp_path / "step-pid"
    code = (
        f"import os, time; open('{marker.as_posix()}', 'w').write(str(os.getpid())); "
        "time.sleep(300)"
    )
    # A copy of the script whose in-container commands are that sleeping shell; the
    # repository's own script is not changed.
    script = SCRIPT.read_text(encoding="utf-8")
    patched = script.replace(
        '--kill-after "$KILL_AFTER" -- "$@" </dev/null',
        f'--kill-after 2 -- shell -c "{code}" </dev/null',
    )
    assert patched != script
    copy = tmp_path / "deploy" / "juristid-nightly-cycle.sh"
    copy.parent.mkdir(parents=True)
    copy.write_text(patched, encoding="utf-8")
    shutil.copy(LIB, copy.parent / "lib.sh")
    env = {
        **_env(host, WINTER_MIDNIGHT),
        "PATH": f"{real_bin}{os.pathsep}{os.environ.get('PATH', '')}",
        "REPO_ROOT": str(ROOT),
        "PYTHON": sys.executable,
        "JURISTID_NIGHTLY_PID_DIR": str(tmp_path / "pids"),
        "DJANGO_SECRET_KEY": os.environ.get("DJANGO_SECRET_KEY", "cycle-test"),
        # 4080 s → 4 s, 2280 s → 2 s; the grace 300 s → 0 s.
        "JURISTID_NIGHTLY_BUDGET_SCALE": "1020",
    }
    (host["nightly"]).mkdir(parents=True, exist_ok=True)
    (host["nightly"] / "PAUSED-government-agenda").write_text("")
    (host["nightly"] / "PAUSED-register-sweep").write_text("")
    # One sleeping step at a time writes the marker (the ECB lane would run beside it).
    (host["nightly"] / "PAUSED-ecb-fx").write_text("")
    (host["nightly"] / "PAUSED-maintenance").write_text("")
    (host["nightly"] / "PAUSED-documents").write_text("")
    cycle = subprocess.Popen(  # noqa: S603
        [BASH, str(copy)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _wait_for(marker, 90)
        step = int(marker.read_text())
        held = subprocess.run(  # noqa: S603
            [FLOCK, "-n", str(host["cycle_lock"]), "true"], check=False
        )
        assert held.returncode != 0, "the cycle holds its lock while the step runs"
        cycle.wait(timeout=120)
    finally:
        if cycle.poll() is None:
            cycle.kill()
    stat = Path(f"/proc/{step}/stat")
    assert not stat.exists() or stat.read_text().rsplit(")", 1)[1].split()[0] in ("Z", "X")
    free = subprocess.run(  # noqa: S603
        [FLOCK, "-n", str(host["cycle_lock"]), "true"], check=False
    )
    assert free.returncode == 0, "the lock is free once the work is gone"
    completed = (host["state"] / f"{WINTER_NIGHT}.completed").read_text(encoding="utf-8")
    assert "register-watch     FAILED" in completed and "rc=124" in completed
