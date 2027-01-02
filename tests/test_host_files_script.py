"""The server's own files follow a signed release (juristid-host-files.sh, docs/adr/0287).

A real Git repository and a clone of it stand in for GitHub and the server; the signatures are
real. Docker and Unraid's `update_cron` are made up.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_release_json import KEYGEN, NEW, OLD, ROOT, _image, needs_tools, sign
from tests.test_update_script import BASH, Server, _write

GIT = shutil.which("git") or "git"
pytestmark = needs_tools

DOCKER = """#!/usr/bin/env bash
[ "${*: -2}" = "config --quiet" ] || exit 97
[ -f "$JURISTID_ENV_FILE" ] && ! grep -q BROKEN "$5"
"""
UPDATE_CRON = '#!/usr/bin/env bash\necho updated >> "$FAKE_DIR/cron-calls"\n'
CRON = "deploy/unraid-main/cron/juristid-backup.cron"


def git(repo: Path, *arguments: str) -> str:
    done = subprocess.run(  # noqa: S603
        [GIT, "-C", str(repo), *arguments],
        check=True,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            **dict.fromkeys(("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"), "T"),
            **dict.fromkeys(("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"), "t@example.invalid"),
        },
    )
    return done.stdout.strip()


class Host(Server):
    """A server whose scripts are a checkout, and the release on offer needs newer ones."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.github, self.repo, self.cron = root / "github", root / "repo", root / "cron"
        self.cron.mkdir()
        shutil.copytree(ROOT / "scripts" / "deploy", self.github / "scripts" / "deploy")
        _write(self.github / "scripts/deploy/HOST_VERSION", "1\n")
        _write(self.github / "deploy/unraid-main/compose.yml", "services: {}\n")
        _write(self.github / CRON, "# old words\n1 1 * * * old\n")
        _write(self.github / "deploy/unraid-main/cron/juristid-other.cron", "2 2 * * * other\n")
        git(self.github, "init", "-q", "-b", "main")
        self.old = self.commit()
        git(root, "clone", "-q", str(self.github), str(self.repo))
        git(self.repo, "checkout", "-q", "--detach", self.old)
        _write(root / "bin" / "docker", DOCKER, run=True)
        _write(root / "bin" / "update_cron", UPDATE_CRON, run=True)
        (self.cron / "juristid-backup.cron").write_text("# old words\n1 1 * * * old\n")
        self.settings(UPDATE_SIGNATURES="1")

    def settings(self, **change: str) -> None:
        compose = self.root / "repo/deploy/unraid-main/compose.yml"
        super().settings(**{"UPDATE_COMPOSE_FILE": str(compose), **change})

    def commit(self, **files: str) -> str:
        for name, text in files.items():
            _write(self.github / name, text)
        git(self.github, "add", "-A")
        git(self.github, "commit", "-q", "--allow-empty", "-m", "x")
        return git(self.github, "rev-parse", "HEAD")

    def offer(self, revision: str, **change: object) -> None:
        name = f"juristid-main-web-{revision[:12]}.tar.gz"
        image = {**_image(), "tag": f"juristid-main-web:{revision[:12]}", "archive": name}
        self.publish(**{"revision": revision, "host_version": 2, "image": image, **change})
        there = self.state / "downloads" / "5"
        shutil.rmtree(there, ignore_errors=True)
        there.mkdir(parents=True)
        for name in ("release.json", "release.json.sig"):
            shutil.copy(self.release / name, there)
        _write(self.state / "offer", "5\n")

    def newer(self, **files: str) -> str:
        more = {"scripts/deploy/HOST_VERSION": "2\n", "scripts/deploy/new.sh": "echo new\n"}
        new = self.commit(**more, **files)
        self.offer(new)
        return new

    def host_files(self, *arguments: str, answer: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            [
                BASH,
                str(self.repo / "scripts/deploy/juristid-host-files.sh"),
                *("--config", str(self.root / "update.env")),
                *arguments,
            ],
            input=answer,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env={
                **os.environ,
                "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
                "FAKE_DIR": str(self.fake),
                "JURISTID_HOST_LOCK": str(self.root / "host-lock"),
                "JURISTID_CYCLE_LOCK": str(self.root / "cycle-lock"),
                "JURISTID_CRON_DIR": str(self.cron),
            },
        )

    @property
    def head(self) -> str:
        return git(self.repo, "rev-parse", "HEAD")


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return Host(tmp_path)


def test_the_files_follow_the_release_on_offer_and_can_go_back(host):
    new = host.newer()
    host.commit(**{"scripts/deploy/new.sh": "echo later\n"})  # main has moved on since
    done = host.host_files(answer="y\n")
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.head == new
    assert (host.repo / "scripts/deploy/new.sh").read_text() == "echo new\n"
    assert "scripts/deploy/new.sh" in done.stderr
    assert not (host.root / "host-lock").exists()
    # Nothing to do the second time.
    assert "nothing newer" in (again := host.host_files("--yes")).stdout + again.stderr
    assert host.host_files("--back", "--yes").returncode == 0
    assert host.head == host.old


def test_nothing_changes_without_a_yes(host):
    host.newer()
    done = host.host_files(answer="\n")
    assert done.returncode == 1 and "you did not say yes" in done.stdout + done.stderr
    assert host.head == host.old and not (host.root / "host-lock").exists()


def test_a_release_with_another_signature_is_not_followed(host):
    host.newer()
    document = host.state / "downloads/5/release.json"
    document.write_bytes(document.read_bytes().replace(b'"r200"', b'"r201"'))
    done = host.host_files("--yes")
    assert done.returncode == 1 and "is not one for this server" in done.stdout + done.stderr
    assert host.head == host.old


def test_a_commit_that_is_not_in_the_repository_is_refused(host):
    host.offer(NEW)
    done = host.host_files("--yes")
    assert done.returncode == 1 and "is not in the repository" in done.stdout + done.stderr
    assert host.head == host.old


def test_a_file_changed_by_hand_is_never_written_over(host):
    host.newer()
    (host.repo / CRON).write_text("mine\n")
    done = host.host_files("--yes")
    assert done.returncode == 1 and "changed by hand" in done.stdout + done.stderr
    assert (host.repo / CRON).read_text() == "mine\n" and host.head == host.old


def test_a_compose_file_that_cannot_be_read_is_taken_back(host):
    host.newer(**{"deploy/unraid-main/compose.yml": "BROKEN\n"})
    done = host.host_files("--yes")
    assert done.returncode == 1 and "cannot be read" in done.stdout + done.stderr
    assert host.head == host.old and not (host.state / "host-files-before").exists()


@pytest.mark.parametrize("name", ["journal", "NEEDS-A-PERSON"])
def test_an_unfinished_update_keeps_its_files(host, name):
    host.newer()
    (host.state / name).mkdir() if name == "journal" else (host.state / name).touch()
    assert host.host_files("--yes").returncode == 1
    assert host.head == host.old


def test_another_job_is_waited_for(host):
    host.newer()
    _write(host.root / "host-lock" / "owner", "owner=release pid=1 x\n")
    assert host.host_files("--yes").returncode == 3
    assert host.head == host.old and (host.root / "host-lock").exists()


def test_the_schedule_is_named_and_changed_only_on_its_own(host):
    host.newer(**{CRON: "# new words\n3 3 * * * new\n"})
    done = host.host_files("--yes")
    assert "--cron (juristid-backup.cron)" in done.stdout + done.stderr
    installed = host.cron / "juristid-backup.cron"
    assert "old" in installed.read_text()

    assert host.host_files("--cron", answer="n\n").returncode == 1
    assert "old" in installed.read_text()
    done = host.host_files("--cron", "--yes")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "-1 1 * * * old" in " ".join(done.stderr.split()).replace("- 1", "-1")
    assert "3 3 * * * new" in installed.read_text()
    (kept,) = (host.state / "cron-before").glob("*/juristid-backup.cron")
    assert "old" in kept.read_text()
    assert (host.fake / "cron-calls").read_text() == "updated\n"
    # One that is not installed is left alone, until it is named.
    assert not (host.cron / "juristid-other.cron").exists()
    assert host.host_files("--cron", "juristid-other.cron", "--yes").returncode == 0
    assert (host.cron / "juristid-other.cron").exists()
    assert host.host_files("--cron", "../x.cron", "--yes").returncode == 1


def test_the_updaters_cron_line_runs_the_script_that_is_there():
    text = (ROOT / "deploy/unraid-main/cron/juristid-update.cron").read_text(encoding="utf-8")
    (line,) = [row for row in text.splitlines() if row and not row.startswith("#")]
    assert line.startswith("* * * * * bash /mnt/user/appdata/juristid-main/repo/")
    assert "scripts/deploy/juristid-update-tick.sh --config " in line
    assert line.endswith("&> /dev/null")


# -- setting the updater up --------------------------------------------------------------------

SETUP_DOCKER = f"""#!/usr/bin/env bash
case "$1" in exec) [ "$2" = juristid-main-web ] && echo {OLD} ;; ps) exit 0 ;; *) exit 97 ;; esac
"""


class Fresh(Host):
    """A server with a checkout and a running version, and nothing of the updater yet."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.app = root / "app"
        self.app.mkdir()
        self.repo = self.repo.rename(self.app / "repo")
        cron = "deploy/unraid-main/cron/juristid-update.cron"
        _write(self.repo / cron, (ROOT / cron).read_text(encoding="utf-8"))
        git(self.repo, "remote", "set-url", "origin", "https://github.com/koda/juristid.git")
        _write(self.app / "config" / "juristid.env", "JURISTID_INSTANCE_ROLE=live\n")
        _write(root / "bin" / "docker", SETUP_DOCKER, run=True)
        _write(root / "bin" / "curl", "#!/usr/bin/env bash\nexit 6\n", run=True)
        (root / "memory").mkdir()

    def setup(self, *arguments: str, answer: str = "saved\n") -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            [BASH, str(self.repo / "scripts/deploy/juristid-updater-setup.sh"), *arguments],
            input=answer,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env={
                **os.environ,
                "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
                "FAKE_DIR": str(self.fake),
                "JURISTID_HOST_LOCK": str(self.root / "host-lock"),
                "JURISTID_CYCLE_LOCK": str(self.root / "cycle-lock"),
                "JURISTID_CRON_DIR": str(self.cron),
                "JURISTID_BACKUP_ROOT": str(self.root / "backups"),
                "JURISTID_MEMORY_DIR": str(self.root / "memory"),
                "JURISTID_MONITOR_NOTIFY": str(self.root / "bin" / "notify"),
            },
        )


@pytest.fixture
def fresh(tmp_path: Path) -> Fresh:
    return Fresh(tmp_path)


def test_the_setup_leaves_a_server_that_believes_the_key_it_showed(fresh, tmp_path):
    done = fresh.setup()
    assert done.returncode == 0, done.stdout + done.stderr
    config = fresh.app / "config"
    shown = "-----BEGIN" + done.stderr.split("-----BEGIN")[1].split("END OPENSSH")[0]
    key = tmp_path / "pasted"
    _write(key, shown + "END OPENSSH PRIVATE KEY-----\n")
    key.chmod(0o600)
    _write(tmp_path / "paper.json", "{}\n")
    sign(key, "juristid-release-live", tmp_path / "paper.json")
    checked = subprocess.run(  # noqa: S603
        [
            str(KEYGEN),
            "-Y",
            "verify",
            "-f",
            str(config / "release-signers"),
            *("-I", "juristid-release-live", "-n", "juristid-release-live"),
            *("-s", str(tmp_path / "paper.json.sig")),
        ],
        input="{}\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert checked.returncode == 0, checked.stderr
    # The private half is nowhere on the server, and not in what a person would send on.
    assert not list((tmp_path / "memory").iterdir())
    assert not [
        p
        for p in fresh.app.rglob("*")
        if p.is_file()
        and "PRIVATE KEY" in p.read_text("utf-8", "ignore")
        and "repo" not in p.relative_to(fresh.app).parts
    ]
    assert "PRIVATE" not in done.stdout
    settings = (config / "update.env").read_text()
    assert "UPDATE_SIGNATURES=1\n" in settings and "UPDATE_REPOSITORY=koda/juristid\n" in settings
    assert f"UPDATE_NOTIFY={tmp_path / 'bin' / 'notify'}\n" in settings
    assert (config / "update.env").stat().st_mode & 0o077 == 0
    assert (fresh.app / "update" / "installed").read_text() == f"SEQUENCE=0\nREVISION={OLD}\n"
    assert (fresh.cron / "juristid-update.cron").exists()

    before = (config / "release-signers").read_text()
    again = fresh.setup(answer="")
    assert again.returncode == 0 and "BEGIN" not in again.stderr
    assert (config / "release-signers").read_text() == before
    assert fresh.setup("--new-key").returncode == 0
    assert (config / "release-signers").read_text() != before


def test_messages_go_where_the_monitor_sends_its_own(fresh):
    _write(fresh.app / "config" / "monitor.env", "MONITOR_NOTIFY=/boot/own notify\n")
    assert fresh.setup().returncode == 0
    settings = (fresh.app / "config" / "update.env").read_text()
    assert "UPDATE_NOTIFY=/boot/own notify\n" in settings


def test_a_key_nobody_saved_leaves_nothing_behind(fresh, tmp_path):
    assert fresh.setup(answer="\n").returncode == 1
    assert not list((tmp_path / "memory").iterdir())
    assert [p.name for p in (fresh.app / "config").iterdir()] == ["juristid.env"]
    assert not (fresh.app / "update").exists()
    assert not (fresh.cron / "juristid-update.cron").exists()


def test_another_kind_of_server_is_left_alone(fresh):
    _write(fresh.app / "config" / "juristid.env", "JURISTID_INSTANCE_ROLE=test\n")
    done = fresh.setup()
    assert done.returncode == 1 and "BEGIN" not in done.stderr
