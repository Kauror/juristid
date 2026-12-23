"""How long backups and releases are kept (docs/adr/0267), run against a synthetic host.

`scripts/deploy/juristid-retention.sh` deletes the only local way back to a point in
time, so what is worth proving is mostly what it does not delete: the newest verified
sets whatever their age, the running release and its way back, anything whose name is
not exactly a set, a dump or a release, and everything at all when the newest set is
not verified. The weekly choice has its own proof: run every night for six weeks, it
always leaves one per week and never thins a week down to none.

The real script runs, with a fake `docker` that answers from text files and `--now`
for the clock.
"""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from django.conf import settings

ROOT = Path(settings.BASE_DIR)
SCRIPT = ROOT / "scripts" / "deploy" / "juristid-retention.sh"
NIGHTLY = ROOT / "deploy" / "unraid-main" / "cron" / "juristid-backup-nightly.sh"
BASH = shutil.which("bash") or "bash"

NOW = dt.datetime(2026, 12, 23, 21, 0, tzinfo=dt.UTC)  # a Wednesday
CURRENT = "c764ee6657a1"
PREVIOUS = "e1d874a10c77"
HELD_IMAGE = "3a7e3be84a97"
OLD = "0b035b16590c"
MARKER = b"--\n-- PostgreSQL database dump complete\n--\n"

FAKE_DOCKER = """#!/usr/bin/env bash
case "$1 $2" in
  "ps -a") cat "$FAKE_DOCKER_DIR/ps-all" ;;
  "ps --format") cat "$FAKE_DOCKER_DIR/ps" ;;
  "images "*) cat "$FAKE_DOCKER_DIR/images" ;;
  *) echo "fake docker: refusing $*" >&2; exit 97 ;;
esac
"""


def _stamp(moment: dt.datetime) -> str:
    return moment.strftime("%Y%m%dT%H%M%SZ")


def _moment(stamp: str) -> dt.datetime:
    return dt.datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.UTC)


def _ago(days: float) -> str:
    return _stamp(NOW - dt.timedelta(days=days))


class Host:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.backups = tmp / "backups" / "juristid-main"
        self.sets = self.backups / "sets"
        self.data = tmp / "appdata" / "juristid-main"
        self.releases = self.data / "releases"
        self.dumps = tmp / "backups" / "databases" / "juristid-main-db"
        self.log = tmp / "retention.log"
        self.lock = tmp / "host-lock"
        self.docker = tmp / "docker"
        for path in (self.sets, self.releases, self.dumps, self.docker, tmp / "bin"):
            path.mkdir(parents=True)
        stub = tmp / "bin" / "docker"
        stub.write_text(FAKE_DOCKER, encoding="utf-8", newline="\n")
        stub.chmod(0o755)
        self.images(running=[CURRENT], present=[CURRENT])

    def images(self, *, running: list[str], present: list[str]) -> None:
        lines = "".join(f"juristid-main-web:{tag}\n" for tag in running)
        # A foreign image whose tag is a prefix of everything must protect nothing.
        (self.docker / "ps").write_text(lines + "minu-reader:2\n", newline="\n")
        (self.docker / "ps-all").write_text(lines + "minu-reader:2\n", newline="\n")
        (self.docker / "images").write_text("".join(f"{t}\n" for t in present), newline="\n")

    def add_set(self, stamp: str, *, verified: bool = True) -> Path:
        path = self.sets / stamp
        path.mkdir()
        dump = f"PGDMP {stamp}".encode()
        sha = hashlib.sha256(dump).hexdigest()
        (path / "database.dump").write_bytes(dump)
        (path / "manifest.json").write_text("{}\n")
        (path / "SHA256SUMS").write_text(f"{sha}  database.dump\n", newline="\n")
        if verified:
            (path / "VERIFIED-L2").write_text(
                f"set={stamp}\nlevel=2\nverified_at=x\ndatabase_sha256={sha}\n", newline="\n"
            )
        return path

    def add_dump(self, stamp: str, *, whole: bool = True) -> None:
        body = b"select 1;\n" + (MARKER if whole else b"")
        for kind in ("juristid", "globals"):
            path = self.dumps / f"juristid-main-db-{kind}-{stamp}.sql.gz"
            path.write_bytes(gzip.compress(body))

    def add_release(self, name: str, days: float, files: dict[str, str] | None = None) -> Path:
        path = self.releases / name
        path.mkdir()
        for file, text in {"run.log": "x\n", **(files or {})}.items():
            (path / file).write_text(text, newline="\n")
        self.age(path, days)
        return path

    def age(self, path: Path, days: float) -> None:
        when = (NOW - dt.timedelta(days=days)).timestamp()
        for item in [*path.rglob("*"), path] if path.is_dir() else [path]:
            os.utime(item, (when, when))

    def run(
        self, *extra: str, apply: bool = True, now: dt.datetime = NOW, dumps: bool = True
    ) -> subprocess.CompletedProcess[str]:
        args = ["--backup-root", self.backups.as_posix(), "--data-root", self.data.as_posix()]
        args += ["--now", _stamp(now)]
        if dumps:
            args += ["--dump-dir", self.dumps.as_posix()]
        if apply:
            args += ["--apply", "--log", self.log.as_posix()]
        return subprocess.run(  # noqa: S603 - a fixed interpreter and a repository script
            [BASH, SCRIPT.as_posix(), *args, *extra],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
            env=self.env(),
        )

    def env(self) -> dict[str, str]:
        return {
            **os.environ,
            "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "FAKE_DOCKER_DIR": self.docker.as_posix(),
            "JURISTID_HOST_LOCK": self.lock.as_posix(),
        }

    def set_names(self) -> list[str]:
        return sorted(p.name for p in self.sets.iterdir())

    def dump_stamps(self, kind: str = "juristid") -> list[str]:
        prefix = f"juristid-main-db-{kind}-"
        return sorted(
            p.name.removeprefix(prefix).removesuffix(".sql.gz")
            for p in self.dumps.glob(f"{prefix}*")
        )

    def release_names(self) -> set[str]:
        return {p.name for p in self.releases.iterdir()}

    def everything(self) -> set[str]:
        return {str(p.relative_to(self.tmp)) for p in self.tmp.rglob("*")}


@pytest.fixture
def host(tmp_path: Path) -> Host:
    host = Host(tmp_path)
    for days in (0, 1, 2):
        host.add_set(_ago(days))
    host.add_release(CURRENT, 0)
    host.add_release(PREVIOUS, 1)
    return host


# -- the two tiers -----------------------------------------------------------------------


def test_a_week_keeps_everything_and_older_weeks_keep_their_newest_verified(host: Host) -> None:
    recent = [_ago(days) for days in (3, 4.5, 6.9)]
    # ISO week 50 is 7–13 December, week 49 is 30 November–6 December.
    week_50 = ["20261207T204501Z", "20261210T204501Z", "20261212T204501Z"]
    week_49 = ["20261201T204501Z", "20261203T204501Z"]
    beyond = ["20261110T204501Z", "20261122T204501Z"]
    for stamp in recent + week_50 + week_49 + beyond:
        host.add_set(stamp)
    host.add_set("20261213T220008Z", verified=False)  # newer, but never verified

    result = host.run()

    assert result.returncode == 0, result.stderr
    newest = [_ago(0), _ago(1), _ago(2)]
    assert host.set_names() == sorted([*newest, *recent, "20261212T204501Z", "20261203T204501Z"])


def test_a_week_with_nothing_verified_keeps_its_newest(host: Host) -> None:
    for stamp in ("20261208T204501Z", "20261209T204501Z"):
        host.add_set(stamp, verified=False)

    assert host.run().returncode == 0

    assert "20261209T204501Z" in host.set_names()
    assert "20261208T204501Z" not in host.set_names()


def test_run_every_night_it_always_leaves_one_a_week(host: Host) -> None:
    """Forty-six nights, two sets a night: whatever is inside the last thirty days,
    every ISO week that had a set still has one, and settled weeks have exactly one."""
    shutil.rmtree(host.sets)
    host.sets.mkdir()
    start = NOW - dt.timedelta(days=45)
    taken: list[dt.datetime] = []
    for night in range(46):
        now = start + dt.timedelta(days=night)
        for moment in (now - dt.timedelta(hours=9), now - dt.timedelta(minutes=5)):
            host.add_set(_stamp(moment))
            taken.append(moment)
        result = host.run(now=now, dumps=False)
        assert result.returncode == 0, result.stderr

        kept = [_moment(name) for name in host.set_names()]
        in_week = [m for m in taken if m >= now - dt.timedelta(days=7)]
        assert set(in_week) <= set(kept), f"night {night}: the last week is whole"
        assert min(kept) >= now - dt.timedelta(days=30)
        for week in {m.isocalendar()[:2] for m in taken}:
            members = [m for m in taken if m.isocalendar()[:2] == week]
            if max(members) < now - dt.timedelta(days=30):
                continue
            left = [m for m in kept if m.isocalendar()[:2] == week]
            assert max(members) in left, f"night {night}: week {week} lost its newest"
            if max(members) < now - dt.timedelta(days=7):
                assert left == [max(members)], f"night {night}: week {week}"
    # A second run the same night changes nothing.
    before = host.set_names()
    assert host.run(now=NOW, dumps=False).returncode == 0
    assert host.set_names() == before


def test_dumps_follow_the_same_rule_with_their_globals(host: Host) -> None:
    kept = [_ago(days) for days in (0.5, 1.5, 6.5)] + ["20261213T230001Z", "20261205T230001Z"]
    dropped = ["20261212T230001Z", "20261208T230001Z", "20261130T230001Z", "20261115T230001Z"]
    for stamp in kept + dropped:
        host.add_dump(stamp)
    host.add_dump("20261206T230001Z", whole=False)  # the week's newest does not read to its end
    manual = host.dumps / "pre-hc-20261024T050958Z.sql.gz"
    manual.write_bytes(b"by hand")

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert host.dump_stamps() == host.dump_stamps("globals") == sorted(kept)
    assert manual.exists()


# -- what is never deleted ---------------------------------------------------------------


def test_the_newest_verified_sets_stay_when_backups_have_stopped(host: Host) -> None:
    shutil.rmtree(host.sets)
    host.sets.mkdir()
    old = [_ago(days) for days in (40, 41, 42, 43, 44)]
    for stamp in old:
        host.add_set(stamp)
        host.add_dump(stamp)

    assert host.run().returncode == 0

    assert host.set_names() == sorted(old[:3])
    assert host.dump_stamps() == sorted(old[:3])


def test_nothing_goes_while_fewer_than_three_sets_are_verified(host: Host) -> None:
    shutil.rmtree(host.sets)
    host.sets.mkdir()
    host.add_set(_ago(0))
    for days in (40, 50, 60):
        host.add_set(_ago(days), verified=False)

    assert host.run().returncode == 0

    assert len(host.set_names()) == 4


def test_the_running_release_its_way_back_and_their_sets_stay(host: Host) -> None:
    shutil.rmtree(host.releases)
    host.releases.mkdir()
    own, back = "20261101T100000Z", "20261031T100000Z"
    for stamp in (own, back, "20261030T100000Z"):
        host.add_set(stamp)
    host.add_release(
        CURRENT,
        50,
        {
            "FRESH_SET.env": f"SET_ID={own}\n",
            "rollback-r191.sh": f"PREVIOUS={PREVIOUS}321a47bfdbad9140d2a7d5586b41\n",
        },
    )
    host.add_release(PREVIOUS, 51, {"FRESH_SET.env": f"SET_ID={back}\n"})
    host.add_release(HELD_IMAGE, 52)
    host.add_release(OLD, 53)
    for tag in ("aaaaaaaaaaaa", "bbbbbbbbbbbb"):  # the two newest kits, not the running one
        host.add_release(tag, 20)
    host.images(running=[CURRENT], present=[CURRENT, HELD_IMAGE])

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert host.release_names() == {
        CURRENT,
        PREVIOUS,
        HELD_IMAGE,
        "aaaaaaaaaaaa",
        "bbbbbbbbbbbb",
    }
    assert {own, back} <= set(host.set_names())
    assert "20261030T100000Z" not in host.set_names()


def test_releases_older_than_a_week_go_and_only_by_exact_name(host: Host) -> None:
    host.add_release(OLD, 8)
    host.add_release(f"{HELD_IMAGE}.try1-d1bug", 8)
    host.add_release("aaaaaaaaaaaa", 6)
    still_used = host.add_release("bbbbbbbbbbbb", 30)
    (still_used / "late.log").write_text("x")  # its newest change is what counts
    for name in ("oneoff-kodanews-20261217", "maint-pins-20261120", "0B035B16590C-x"):
        host.add_release(name, 40)
    manifest = host.releases / f"release-manifest-{OLD}.txt"
    manifest.write_text("x")
    host.age(manifest, 20)
    note = host.releases / "notes.txt"
    note.write_text("x")
    host.age(note, 20)

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert host.release_names() == {
        CURRENT,
        PREVIOUS,
        "aaaaaaaaaaaa",
        "bbbbbbbbbbbb",
        "oneoff-kodanews-20261217",
        "maint-pins-20261120",
        "0B035B16590C-x",
        "notes.txt",
    }


def test_a_kept_release_keeps_its_manifest(host: Host) -> None:
    """The live release can be older than a week; its manifest and its way back's go with
    their kits, not with their own dates."""
    kits = {
        CURRENT: {"rollback-r191.sh": f"PREVIOUS={PREVIOUS}321a47bfdbad9140d2a7d5586b41\n"},
        PREVIOUS: {},
        HELD_IMAGE: {},
        "dddddddddddd": {"KEEP": ""},
        OLD: {},
    }
    shutil.rmtree(host.releases)
    host.releases.mkdir()
    for days, (tag, files) in enumerate(kits.items(), start=30):
        host.add_release(tag, days, files)
    for tag in ("aaaaaaaaaaaa", "bbbbbbbbbbbb"):  # the two newest kits
        host.add_release(tag, 20)
    host.images(running=[CURRENT], present=[CURRENT, HELD_IMAGE])
    tags = host.release_names()
    for tag in tags:
        manifest = host.releases / f"release-manifest-{tag}.txt"
        manifest.write_text("x")
        host.age(manifest, 40)

    result = host.run()

    assert result.returncode == 0, result.stderr
    kept = tags - {OLD}
    assert host.release_names() == kept | {f"release-manifest-{tag}.txt" for tag in kept}


def test_a_folder_marked_keep_stays(host: Host) -> None:
    for name in ("20261001T080308Z", "20261002T080308Z"):
        host.add_set(name)
    (host.sets / "20261001T080308Z" / "KEEP").touch()
    host.add_release(OLD, 40, {"KEEP": ""})

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert "20261001T080308Z" in host.set_names()
    assert "20261002T080308Z" not in host.set_names()
    assert OLD in host.release_names()


def test_other_names_beside_the_sets_and_the_pools_are_left_alone(host: Host) -> None:
    for name in ("20261001T080308Z.partial", "keep-20261001T080308Z", "20261001"):
        (host.sets / name).mkdir()
        host.age(host.sets / name, 80)
    pool = host.backups / "evidence" / "aa" / "one.bin"
    pool.parent.mkdir(parents=True)
    pool.write_bytes(b"one")
    host.age(host.backups / "evidence", 80)
    host.add_set("20261001T080308Z")

    result = host.run()

    assert result.returncode == 0, result.stderr
    assert {"20261001T080308Z.partial", "keep-20261001T080308Z", "20261001"} <= set(
        host.set_names()
    )
    assert "20261001T080308Z" not in host.set_names()
    assert pool.exists()


@pytest.mark.skipif(os.name != "posix", reason="symlinks")
def test_a_symlink_is_never_followed_or_removed(host: Host) -> None:
    outside = host.tmp / "outside"
    outside.mkdir()
    (outside / "file").write_text("x")
    (host.sets / "20261001T080308Z").symlink_to(outside)
    (host.releases / OLD).symlink_to(outside)

    assert host.run().returncode == 0

    assert (outside / "file").exists()
    assert (host.sets / "20261001T080308Z").is_symlink()
    assert (host.releases / OLD).is_symlink()

    real = host.backups / "real-sets"
    host.sets.rename(real)
    host.sets.symlink_to(real)
    result = host.run()
    assert result.returncode == 1
    assert "is a symlink" in result.stderr


# -- when it does nothing at all ----------------------------------------------------------


def _refused(host: Host, message: str, **kwargs: object) -> None:
    host.add_set("20261001T080308Z")
    host.add_release(OLD, 40)
    before = host.everything()
    result = host.run(**kwargs)  # type: ignore[arg-type]
    assert result.returncode == 1, result.stdout
    assert message in result.stderr
    assert host.everything() - before <= {host.log.name}
    assert before <= host.everything()


def test_it_refuses_when_the_newest_set_is_not_verified(host: Host) -> None:
    (host.sets / _ago(0) / "VERIFIED-L2").unlink()
    _refused(host, "is not verified; nothing deleted")


def test_a_proof_that_names_another_set_or_dump_is_no_proof(host: Host) -> None:
    shutil.copy(host.sets / _ago(1) / "VERIFIED-L2", host.sets / _ago(0) / "VERIFIED-L2")
    _refused(host, "is not verified; nothing deleted")


def test_it_refuses_when_the_newest_set_no_longer_hashes(host: Host) -> None:
    (host.sets / _ago(0) / "database.dump").write_bytes(b"rotten")
    _refused(host, "no longer hashes")


def test_it_refuses_when_the_newest_dump_is_cut_short(host: Host) -> None:
    host.add_dump(_ago(1.5))
    host.add_dump(_ago(0.5), whole=False)
    _refused(host, "does not read to its end")


def test_it_refuses_a_clock_behind_the_newest_set(host: Host) -> None:
    _refused(host, "is dated after now", now=NOW - dt.timedelta(days=1))


def test_it_refuses_without_a_running_release(host: Host) -> None:
    host.images(running=[], present=[CURRENT])
    _refused(host, "no running juristid-main-web container")


def test_it_refuses_when_docker_does_not_answer(host: Host) -> None:
    (host.docker / "images").unlink()
    _refused(host, "docker images failed")


def test_a_held_host_lock_means_another_night(host: Host) -> None:
    host.add_set("20261001T080308Z")
    host.lock.mkdir()
    (host.lock / "owner").write_text("owner=r192 d2 pid=1 2026-12-23T20:59:00Z\n")

    result = host.run()

    assert result.returncode == 3
    assert "20261001T080308Z" in host.set_names()
    assert host.lock.exists()


# -- the dry run, the log, an interrupted run ----------------------------------------------


def test_without_apply_it_only_says_what_it_would_delete(host: Host) -> None:
    host.add_set("20261001T080308Z")
    host.add_dump(_ago(0.5))
    host.add_release(OLD, 40)
    before = host.everything()

    result = host.run(apply=False)

    assert result.returncode == 0, result.stderr
    assert host.everything() == before
    would = [line for line in result.stdout.splitlines() if line.startswith("would delete\t")]
    assert [line.rsplit("/", 1)[-1] for line in would] == ["20261001T080308Z", OLD]
    assert "would delete 1 of 4 sets" in result.stdout


def test_every_deletion_is_one_line_in_the_log(host: Host) -> None:
    host.add_set("20261001T080308Z")
    host.add_release(OLD, 40)

    result = host.run()

    assert result.returncode == 0, result.stderr
    lines = [line.split("\t") for line in host.log.read_text(encoding="utf-8").splitlines()]
    assert [(line[1], line[3].rsplit("/", 1)[-1]) for line in lines] == [
        ("DELETED", "20261001T080308Z"),
        ("DELETED", OLD),
    ]
    assert not host.lock.exists(), "the host lock is released"


def test_apply_needs_a_log(host: Host) -> None:
    result = host.run("--apply", apply=False)
    assert result.returncode == 1
    assert "--apply needs --log" in result.stderr


def test_the_next_run_finishes_an_interrupted_deletion(host: Host) -> None:
    left = host.sets / "20261001T080308Z.deleting"
    left.mkdir()
    (left / "database.dump").write_bytes(b"half")

    assert host.run().returncode == 0

    assert not left.exists()


# -- the nightly wrapper ---------------------------------------------------------------------


def _nightly(host: Host, backup_rc: int, retention_rc: int = 0) -> tuple[int, str, list[str]]:
    repo = host.tmp / "repo"
    deploy = repo / "scripts" / "deploy"
    deploy.mkdir(parents=True)
    calls = host.tmp / "calls"
    for name, body in {
        "juristid-backup.sh": f"exit {backup_rc}\n",
        "juristid-check-backup-age.sh": "exit 0\n",
        "juristid-retention.sh": (
            f'printf "%s\\n" "$*" >> "{calls.as_posix()}"\nexit {retention_rc}\n'
        ),
    }.items():
        (deploy / name).write_text(f"#!/usr/bin/env bash\n{body}", encoding="utf-8", newline="\n")
    logs = host.tmp / "logs"
    logs.mkdir(exist_ok=True)
    args = {
        "--repo": repo,
        "--data-root": host.data,
        "--backup-root": host.backups,
        "--log-dir": logs,
    }
    result = subprocess.run(  # noqa: S603
        [
            BASH,
            NIGHTLY.as_posix(),
            *[part for key, value in args.items() for part in (key, value.as_posix())],
            "--rpo-hours",
            "24",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
        env={**host.env(), "JURISTID_NOTIFY": "/nonexistent"},
    )
    log = next(logs.glob("*-backup.log")).read_text(encoding="utf-8")
    return result.returncode, log, calls.read_text().splitlines() if calls.exists() else []


def test_the_nightly_run_applies_the_rule_after_a_sealed_set(host: Host) -> None:
    rc, log, calls = _nightly(host, backup_rc=0)

    assert rc == 0
    assert "OK retention" in log
    [call] = calls
    assert "--apply --log" in call
    assert f"--dump-dir {host.dumps.as_posix()}" in call


def test_a_failed_backup_deletes_nothing(host: Host) -> None:
    rc, log, calls = _nightly(host, backup_rc=1)

    assert rc == 1
    assert calls == []
    assert "SKIP retention: no set was sealed tonight" in log


def test_a_failed_retention_does_not_fail_the_backup(host: Host) -> None:
    rc, log, _ = _nightly(host, backup_rc=0, retention_rc=1)

    assert rc == 0
    assert "WARN retention exit 1" in log


def test_the_retention_can_be_paused(host: Host) -> None:
    (host.tmp / "logs").mkdir()
    (host.tmp / "logs" / "RETENTION-PAUSED").touch()

    _, log, calls = _nightly(host, backup_rc=0)

    assert calls == []
    assert "SKIP retention" in log
