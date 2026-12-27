"""A test instance holds no copy of the public site's tunnel (docs/adr/0271).

A data root copied from the live server brings the tunnel's folder along, and a plain
`docker compose up -d` starts the tunnel. The deployment preflight and the updater say so
before anything starts. The live instance, whose folder it is, is never held up.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from django.conf import settings

ROOT = Path(settings.BASE_DIR)
SCRIPTS = ROOT / "scripts" / "deploy"
BASH = shutil.which("bash") or "bash"
SAYS = "holds the public site's tunnel"


def _data_root(tmp_path: Path, role: str, *, files: bool = True) -> Path:
    data = tmp_path / "data"
    (data / "config").mkdir(parents=True)
    (data / "config" / "juristid.env").write_text(
        f"JURISTID_INSTANCE_ROLE={role}\n", encoding="utf-8", newline="\n"
    )
    (data / "cloudflared").mkdir()
    if files:
        (data / "cloudflared" / "config.yml").write_text("tunnel: x\n", encoding="utf-8")
    return data


def _run(tmp_path: Path, script: str, *arguments: str) -> subprocess.CompletedProcess[str]:
    fakes = tmp_path / "bin"
    fakes.mkdir(exist_ok=True)
    for name in ("docker", "jq", "flock"):
        stub = fakes / name
        stub.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8", newline="\n")
        stub.chmod(0o755)
    return subprocess.run(  # noqa: S603 - a fixed interpreter and a repository script
        [BASH, (SCRIPTS / script).as_posix(), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
        env={
            **os.environ,
            "PATH": f"{fakes}{os.pathsep}{os.environ['PATH']}",
            "JURISTID_CYCLE_LOCK": (tmp_path / "cycle.lock").as_posix(),
            "JURISTID_HOST_LOCK": (tmp_path / "host.lock").as_posix(),
        },
    )


def _preflight(tmp_path: Path, data: Path) -> str:
    compose = tmp_path / "compose.yml"
    compose.write_text("services: {}\n", encoding="utf-8")
    done = _run(
        tmp_path,
        "juristid-deploy-preflight.sh",
        "--repo",
        tmp_path.as_posix(),
        "--target",
        "a" * 40,
        "--compose-file",
        compose.as_posix(),
        "--env-file",
        (data / "config" / "juristid.env").as_posix(),
    )
    # It got as far as the last section, so what it says is all it has to say.
    assert "The nightly cycle" in done.stdout, done.stdout + done.stderr
    return done.stdout + done.stderr


def test_the_preflight_stops_a_test_instance_that_has_the_tunnels_folder(tmp_path: Path) -> None:
    said = _preflight(tmp_path, _data_root(tmp_path, "test"))
    assert [line for line in said.splitlines() if line.startswith("FAIL") and SAYS in line], said


@pytest.mark.parametrize(
    ("role", "files"), [("live", True), ("", True), ("tset", True), ("test", False)]
)
def test_the_preflight_lets_every_other_instance_pass(
    tmp_path: Path, role: str, files: bool
) -> None:
    assert SAYS not in _preflight(tmp_path, _data_root(tmp_path, role, files=files))


@pytest.mark.parametrize(("present", "warned"), [(True, False), (False, True)])
def test_the_preflight_names_a_missing_file_that_web_mounts(
    tmp_path: Path, present: bool, warned: bool
) -> None:
    data = _data_root(tmp_path, "live")
    if present:
        (data / "config" / "register-watch.env").touch()
    said = _preflight(tmp_path, data)
    assert ("register-watch.env is not a file" in said) is warned
    assert "FAIL: " + str(data) not in said


def _update(tmp_path: Path, data: Path, role: str) -> str:
    for name in ("backups", "release"):
        (tmp_path / name).mkdir()
    (tmp_path / "compose.yml").write_text("services: {}\n", encoding="utf-8")
    config = tmp_path / "update.env"
    config.write_text(
        f"UPDATE_KEY_CLASS={role}\n"
        f"UPDATE_SIGNERS_FILE={(tmp_path / 'signers').as_posix()}\n"
        f"UPDATE_COMPOSE_FILE={(tmp_path / 'compose.yml').as_posix()}\n"
        f"UPDATE_DATA_ROOT={data.as_posix()}\n"
        f"UPDATE_BACKUP_ROOT={(tmp_path / 'backups').as_posix()}\n",
        encoding="utf-8",
        newline="\n",
    )
    config.chmod(0o600)
    release = (tmp_path / "release").as_posix()
    done = _run(
        tmp_path, "juristid-update.sh", "--config", config.as_posix(), "--release-dir", release
    )
    assert done.returncode != 0  # an empty release folder installs nothing anywhere
    return done.stdout + done.stderr


def test_the_updater_stops_a_test_instance_that_has_the_tunnels_folder(tmp_path: Path) -> None:
    data = _data_root(tmp_path, "test")
    assert SAYS in _update(tmp_path, data, "test")
    assert not (data / "update").exists()


@pytest.mark.parametrize(("role", "files"), [("live", True), ("test", False)])
def test_the_updater_goes_on_everywhere_else(tmp_path: Path, role: str, files: bool) -> None:
    data = _data_root(tmp_path, role, files=files)
    assert SAYS not in _update(tmp_path, data, role)
    assert (data / "update").is_dir()
