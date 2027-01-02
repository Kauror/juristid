"""`scripts/deploy/juristid-export.sh`: it runs beside nothing that writes (docs/adr/0268 §6).

The script itself, with stand-ins for `docker`, `flock` and `install` on PATH.
Nothing reaches Docker or a real lock.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from django.conf import settings

ROOT = Path(settings.BASE_DIR)
SCRIPT = ROOT / "scripts" / "deploy" / "juristid-export.sh"
BASH = shutil.which("bash") or "bash"

#: 2026-12-23 12:00 and 20:00 in Tallinn, and 2026-07-01 19:59 and 20:00 there.
NOON, EVENING = 1798020000, 1798048800
SUMMER_LAST, SUMMER_LATE = 1782925140, 1782925200

DOCKER = r"""#!/usr/bin/env bash
echo "$*" >> "$FAKE/docker"
if [ "$1" = inspect ]; then
  case "$3" in *Mounts*) cat "$FAKE/mount" 2>/dev/null ;; *) cat "$FAKE/image" ;; esac
  exit 0
fi
if [ "$1" = rm ]; then exit 0; fi
if [ "$1" = exec ] && [[ "$*" == *"juristid-main-db psql "* ]]; then
  cat "$FAKE/quick" 2>/dev/null; exit
fi
if [ "$1" = exec ]; then [[ "$*" != *poll ]] || cat "$FAKE/answer"; exit 0; fi
echo "tag=$JURISTID_IMAGE_TAG" >> "$FAKE/docker"
cat "$JURISTID_HOST_LOCK/owner" > "$FAKE/lock-during"
prev=""
for word in "$@"; do
  if [ "$prev" = -f ] && [[ "$word" != *compose.yml ]]; then cat "$word" > "$FAKE/override"; fi
  prev="$word"
done
exit "$(cat "$FAKE/exit" 2>/dev/null || echo 0)"
"""
FLOCK = '#!/usr/bin/env bash\n[ ! -e "$FAKE/cycle-held" ]\n'
INSTALL = '#!/usr/bin/env bash\necho "$*" >> "$FAKE/install"\nmkdir -p "${@: -1}"\n'


class Host:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.fake = root / "fake"
        self.lock = root / "host-lock"
        self.out = root / "share"
        self.data = root / "appdata" / "juristid-main"
        self.backups = root / "backups"
        for folder in (self.fake, self.out, self.data, self.backups, root / "bin"):
            folder.mkdir(parents=True)
        (self.fake / "image").write_text("juristid-main-web:abc123def456\n")
        for name, body in (("docker", DOCKER), ("flock", FLOCK), ("install", INSTALL)):
            path = root / "bin" / name
            path.write_text(body, encoding="utf-8", newline="\n")
            path.chmod(0o755)

    def run(self, *extra: str, now: int = NOON, out: Path | None = None, requested: bool = False):
        environment = {
            **os.environ,
            "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "FAKE": self.fake.as_posix(),
            "JURISTID_HOST_LOCK": self.lock.as_posix(),
            "JURISTID_CYCLE_LOCK": (self.root / "cycle.lock").as_posix(),
            "JURISTID_EXPORT_NOW": str(now),
        }
        arguments = [
            "--compose-file",
            (ROOT / "deploy/unraid-main/compose.yml").as_posix(),
            "--data-root",
            self.data.as_posix(),
            "--backup-root",
            self.backups.as_posix(),
        ]
        by_hand = [
            "--out",
            (out or self.out).as_posix(),
            "--by",
            "haldur@example.invalid",
            "--reason",
            "kolimise proov",
        ]
        arguments += ["--requested"] if requested else by_hand
        return subprocess.run(  # noqa: S603 - a fixed interpreter and a repository path
            [BASH, SCRIPT.as_posix(), *arguments, *extra],
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )

    def docker(self) -> str:
        path = self.fake / "docker"
        return path.read_text(encoding="utf-8") if path.exists() else ""


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


def test_it_runs_the_live_image_under_the_lock_with_its_own_ceiling(host):
    result = host.run("--memory", "1500m")

    assert result.returncode == 0, result.stderr
    called = host.docker()
    assert "run --rm --no-deps -T --name juristid-data-export" in called
    assert "timeout -k 30 7200 nice -n 19 python manage.py export_all_data" in called
    assert "--reason kolimise proov" in called
    assert "--zip-mb 1000" in called
    assert "tag=abc123def456" in called
    override = (host.fake / "override").read_text()
    assert "mem_limit: 1500m" in override
    assert "memswap_limit: 1500m" in override
    assert "-m 0700 -o 10001 -g 10001" in (host.fake / "install").read_text()
    assert (host.fake / "lock-during").read_text().startswith("owner=data-export ")
    assert not host.lock.exists()


def test_a_failed_export_fails_the_script_and_leaves_no_container_and_no_lock(host):
    (host.fake / "exit").write_text("1")

    result = host.run()

    assert result.returncode == 1
    assert "rm -f juristid-data-export" in host.docker()
    assert not host.lock.exists()


def test_it_refuses_while_a_release_or_the_cycle_runs(host):
    (host.fake / "cycle-held").touch()

    result = host.run()

    assert result.returncode != 0
    assert "Nothing was exported" in result.stderr
    assert host.docker() == ""
    assert not host.lock.exists()


def test_it_refuses_while_a_backup_or_sync_runs_and_leaves_their_lock(host):
    host.lock.mkdir()
    (host.lock / "owner").write_text(f"owner=backup pid={os.getpid()} now\n")

    result = host.run()

    assert result.returncode != 0
    assert "owner=backup" in result.stderr
    assert host.docker() == ""
    assert (host.lock / "owner").exists()


@pytest.mark.parametrize(
    ("now", "allowed"),
    [(NOON, True), (EVENING, False), (SUMMER_LAST, True), (SUMMER_LATE, False)],
)
def test_it_starts_only_where_its_limit_ends_before_the_night(host, now, allowed):
    result = host.run(now=now)

    assert (result.returncode == 0) is allowed, result.stderr
    assert ("in Tallinn" in result.stderr) is not allowed


def test_it_refuses_a_folder_the_nightly_copies_take(host):
    for inside in (host.data.parent / "eksport", host.data / "eksport", host.backups / "sets"):
        inside.mkdir()
        result = host.run(out=inside)
        assert result.returncode != 0
        assert "copied every night" in result.stderr
    assert host.docker() == ""


def test_it_refuses_an_image_that_is_no_release(host):
    (host.fake / "image").write_text("somebody/else:latest\n")

    result = host.run()

    assert result.returncode != 0
    assert "not a release image" in result.stderr
    assert not host.lock.exists()


def test_it_refuses_the_wrong_stack_and_a_mistyped_argument(host):
    assert "juristid-test" in host.run("--project", "juristid-test").stderr
    assert "unknown argument" in host.run("--resrve-gb", "1").stderr
    assert host.docker() == ""


def test_a_killed_export_is_named_so_that_it_is_deleted(tmp_path):
    host = Host(tmp_path)
    left = host.out / "juristid-eksport" / "juristid-eksport-2026-12-23-1200-zip.pooleli"
    left.mkdir(parents=True)
    (host.fake / "exit").write_text("137")

    result = host.run()

    assert result.returncode == 137
    assert f"delete it: {left.as_posix()}" in result.stdout + result.stderr


# -- --requested: what cron runs for Haldus → Eksport (§10) --------------------------------


@pytest.fixture
def asked(host):
    folder = host.out / "eksport"
    folder.mkdir()
    (host.fake / "mount").write_text(folder.as_posix() + "\n")
    (host.fake / "quick").write_text("ASK\n")
    (host.fake / "answer").write_text("DUE\n")
    return host


POLL = "data_export_requests poll"


def test_with_nothing_to_do_the_application_is_not_asked(asked):
    """docs/adr/0285: one question to the running database, and the firing ends."""
    kept = "juristid-eksport-2026-12-23-1200-zip"
    (asked.out / "eksport" / kept).mkdir()
    (asked.fake / "quick").write_text(f"NOTHING {kept}\n")

    result = asked.run(requested=True)

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert asked.docker().count("psql ") == 1
    assert POLL not in asked.docker()


@pytest.mark.parametrize("answer", ["", "ASK\n", "ASK juristid-eksport-a\n", "NOTHINGS\n"])
def test_any_other_answer_asks_the_application(asked, answer):
    (asked.fake / "quick").write_text(answer)

    result = asked.run(requested=True)

    assert result.returncode == 0, result.stderr
    assert "data_export_requests run-next" in asked.docker()


@pytest.mark.parametrize("answer", ["NOTHING\n", "NOTHING juristid-eksport-ab\n"])
def test_a_folder_no_finished_export_owns_is_the_applications_to_delete(asked, answer):
    (asked.out / "eksport" / "juristid-eksport-a").mkdir()
    (asked.fake / "quick").write_text(answer)
    (asked.fake / "answer").write_text("NOTHING\n")

    assert asked.run(requested=True).returncode == 0
    assert asked.docker().count(POLL) == 1


def test_with_the_database_away_the_application_is_asked_and_it_is_said(asked):
    (asked.fake / "quick").unlink()
    (asked.fake / "answer").unlink()

    result = asked.run(requested=True)

    assert result.returncode != 0
    assert "the quick question failed" in result.stdout
    assert "unexpected answer" in result.stderr


def test_a_request_is_made_into_the_applications_own_folder(asked):
    result = asked.run(requested=True)

    assert result.returncode == 0, result.stderr
    called = asked.docker()
    assert "exec juristid-main-web python manage.py data_export_requests poll" in called
    assert "nice -n 19 python manage.py data_export_requests run-next --reserve-gb 20" in called
    assert "/eksport web" not in called
    assert "interrupted" not in called
    assert (asked.fake / "lock-during").read_text().startswith("owner=data-export ")
    assert not asked.lock.exists()


def test_with_nothing_asked_for_it_is_silent_and_takes_no_lock(asked):
    (asked.fake / "answer").write_text("NOTHING\n")

    result = asked.run(requested=True)

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert "run --rm" not in asked.docker()


def test_where_the_application_has_no_folder_nothing_happens(host):
    result = host.run(requested=True)

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert "exec" not in host.docker()


def test_a_request_waits_for_the_day_and_for_a_free_lock_but_deleting_does_not(asked):
    evening = asked.run(requested=True, now=EVENING)
    (asked.fake / "cycle-held").touch()
    release = asked.run(requested=True)

    for result in (evening, release):
        assert result.returncode == 0, result.stderr
        assert result.stdout.startswith("waits: ")
    called = asked.docker()
    assert called.count("data_export_requests poll") == 2
    assert "run --rm" not in called


def test_a_killed_export_is_written_down_as_ended(asked):
    (asked.fake / "exit").write_text("137")

    result = asked.run(requested=True)

    assert result.returncode == 137
    called = asked.docker()
    assert called.index("rm -f juristid-data-export") < called.index("requests interrupted")
    assert not asked.lock.exists()


def test_a_request_does_not_take_a_persons_arguments(asked):
    result = asked.run("--by", "keegi@example.invalid", requested=True)

    assert result.returncode != 0
    assert asked.docker() == ""
