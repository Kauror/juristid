"""The program that makes the signing keys: where each half goes, and when it stops."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.keys import make_release_keys as program

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "scripts" / "deploy" / "juristid-publishing-keys.sh"
WORD = "only for this test"
needs_ssh = pytest.mark.skipif(not shutil.which("ssh-keygen"), reason="ssh-keygen is not here")


class GitHub:
    def __init__(self):
        self.secrets: dict[str, str] = {}
        self.branches = [{"name": "main", "type": "branch"}]
        self.custom = True
        self.environments = {"release-test", "release-live"}
        self.said: list[tuple[str, ...]] = []

    def __call__(self, *arguments, given=None):
        self.said.append(arguments)
        if arguments[:2] == ("secret", "set"):
            self.secrets[arguments[arguments.index("--env") + 1]] = given
            return ""
        path = arguments[1].split("/environments/")[1]
        name, _, rest = path.partition("/")
        if name not in self.environments:
            raise program.Stopped("404")
        if rest == "deployment-branch-policies":
            return json.dumps({"branch_policies": self.branches})
        if rest == "secrets":
            held = [{"name": program.SECRET}] if name in self.secrets else []
            return json.dumps({"secrets": held})
        return json.dumps({"deployment_branch_policy": {"custom_branch_policies": self.custom}})


@pytest.fixture
def github(monkeypatch, tmp_path):
    fake = GitHub()
    monkeypatch.setattr(program, "gh", fake)
    monkeypatch.setattr(program, "SIGNERS", tmp_path / "release-signers")
    real = subprocess.run

    def typed(command, **options):
        """A person who types the passphrase."""
        if "-t" in command:
            command = [*command, "-N", fake.word]
        return real(command, **options)

    fake.word = WORD
    monkeypatch.setattr(program.subprocess, "run", typed)
    return fake


@pytest.fixture
def sticks(tmp_path):
    made = [tmp_path / "one", tmp_path / "two"]
    for stick in made:
        stick.mkdir()
    return made


@needs_ssh
def test_each_half_goes_where_it_belongs(github, sticks, capfd):
    program.make("example/app", sticks)
    listed = program.SIGNERS.read_text().splitlines()
    assert [line.split()[0] for line in listed] == [
        "juristid-publish-live",
        "juristid-release-live",
        "juristid-release-live",
        "juristid-release-test",
    ]
    assert all(line.split()[1] == f'namespaces="{line.split()[0]}"' for line in listed)
    assert set(github.secrets) == {"release-test", "release-live"}
    assert github.secrets["release-test"] != github.secrets["release-live"]
    # Nothing that is a key was printed, put on a command line, or left beside the public list.
    said = " ".join(" ".join(a) for a in github.said) + "".join(capfd.readouterr())
    assert "PRIVATE KEY" not in said
    assert "PRIVATE KEY" not in program.SIGNERS.read_text()
    names = {f"{p}-spare{end}" for p in program.SPARES for end in ("", ".pub")}
    for stick in sticks:
        assert {f.name for f in stick.iterdir()} == names
        assert all(program.locked(stick / f"{p}-spare") for p in program.SPARES)


@needs_ssh
def test_what_the_keys_sign_is_believed(github, sticks, tmp_path):
    program.make("example/app", sticks)
    for name, secret in github.secrets.items():
        key, paper = tmp_path / name, tmp_path / f"{name}.json"
        key.write_text(secret, newline="\n")
        key.chmod(0o600)
        paper.write_text("{}")
        kind = f"juristid-{name}"
        sign = ["ssh-keygen", "-q", "-Y", "sign", "-f", str(key), "-n", kind, str(paper)]
        subprocess.run(sign, check=True, capture_output=True)
        verify = ["ssh-keygen", "-Y", "verify", "-f", str(program.SIGNERS), "-I", kind, "-n", kind]
        subprocess.run(
            [*verify, "-s", f"{paper}.sig"], input=b"{}", check=True, capture_output=True
        )


@needs_ssh
def test_a_spare_without_a_passphrase_is_not_kept(github, sticks):
    github.word = ""
    with pytest.raises(program.Stopped, match="needs a passphrase"):
        program.make("example/app", sticks)
    assert not github.secrets and not list(sticks[0].iterdir())
    assert not program.SIGNERS.exists()


@pytest.mark.parametrize(
    ("change", "says"),
    [
        (lambda g, s: g.environments.discard("release-live"), "is not there"),
        (lambda g, s: setattr(g, "custom", False), "other branches"),
        (lambda g, s: g.branches.append({"name": "feat/*", "type": "branch"}), "other branches"),
        (lambda g, s: setattr(g, "branches", [{"name": "main", "type": "tag"}]), "other branches"),
        (lambda g, s: g.secrets.update({"release-live": "x"}), "holds a key already"),
        (lambda g, s: (s[1] / "juristid-publish-live-spare").touch(), "holds a spare key"),
        (lambda g, s: s[1].rmdir(), "is not there"),
        (lambda g, s: program.SIGNERS.touch(), "lists keys already"),
    ],
)
def test_it_stops_before_it_makes_anything(github, sticks, change, says):
    change(github, sticks)
    before = dict(github.secrets)
    with pytest.raises(program.Stopped, match=says):
        program.make("example/app", sticks)
    assert github.secrets == before
    assert not list(sticks[0].iterdir())


def test_the_workflow_reads_the_secret_by_this_name():
    workflow = (ROOT / ".github" / "workflows" / "sign-release.yml").read_text(encoding="utf-8")
    assert f"secrets.{program.SECRET} " in workflow
    assert "environment: release-${{ matrix.class }}" in workflow


def on_the_server(folder: Path, word: str, token: str) -> subprocess.CompletedProcess[str]:
    ask = folder.parent / "ask"
    ask.write_text(f"#!/bin/sh\necho '{word}'\n")
    ask.chmod(0o700)
    return subprocess.run(
        ["bash", str(SERVER), str(folder)],
        input=token,
        text=True,
        capture_output=True,
        env={**os.environ, "SSH_ASKPASS": str(ask), "SSH_ASKPASS_REQUIRE": "force"},
    )


on_linux = pytest.mark.skipif(sys.platform == "win32", reason="Windows has no file modes")
TOKEN = "github_pat_" + "a1B2" * 10  # made up


@needs_ssh
@on_linux
def test_the_servers_files_are_made_once_and_closed(tmp_path):
    folder = tmp_path / "keys"
    folder.mkdir()
    done = on_the_server(folder, WORD, TOKEN + "\n")
    assert done.returncode == 0, done.stderr
    files = {f.name: f.read_bytes() for f in folder.iterdir()}
    assert set(files) == {"publishing-key", "publishing-key.pub", "sealing-key.pem", "github-token"}
    assert program.locked(folder / "publishing-key")
    for name in ("publishing-key", "sealing-key.pem", "github-token"):
        assert (folder / name).stat().st_mode & 0o777 == 0o600
    said = done.stdout + done.stderr
    assert "PRIVATE KEY" not in said and TOKEN not in said and WORD not in said
    public = (folder / "publishing-key.pub").read_text().split()
    principal = "juristid-publish-live"
    line = f'{principal} namespaces="{principal}" {public[0]} {public[1]} {principal}'
    assert line in done.stdout.splitlines()
    # Again: nothing is made anew.
    assert on_the_server(folder, WORD, "").returncode == 0
    assert files == {f.name: f.read_bytes() for f in folder.iterdir()}


@needs_ssh
@on_linux
@pytest.mark.parametrize(
    ("word", "token", "missing"),
    [("", TOKEN, "publishing-key"), (WORD, "not a token", "github-token")],
)
def test_the_server_keeps_no_open_key_and_no_wrong_token(tmp_path, word, token, missing):
    folder = tmp_path / "keys"
    folder.mkdir()
    done = on_the_server(folder, word, token + "\n")
    assert done.returncode == 1 and "STOPPED" in done.stderr
    assert not (folder / missing).exists()
