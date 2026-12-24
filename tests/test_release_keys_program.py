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
        self.secrets: dict[str, bytes] = {}
        self.branches = [{"name": "main", "type": "branch"}]
        self.custom = True
        self.environments = {"release-test", "release-live"}
        self.said: list[tuple[str, ...]] = []
        self.refused: set[str] = set()

    def __call__(self, *arguments, given=None):
        self.said.append(arguments)
        if arguments[:2] == ("repo", "view"):
            return "example/app\n"
        if arguments[:2] == ("secret", "set"):
            name = arguments[arguments.index("--env") + 1]
            if name in self.refused:
                raise program.Stopped("500")
            self.secrets[name] = given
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
    monkeypatch.setattr(program, "GH", (sys.executable,))
    # A temporary folder is on this computer's drive; here a folder of its own stands for a stick.
    fake.drives = {"one": 1, "two": 2}
    monkeypatch.setattr(program, "drive", lambda path: fake.drives.get(path.name, 0))
    real = subprocess.run

    def typed(command, **options):
        """A person who types the passphrase."""
        if "-t" in command:
            if fake.pulled_out:
                raise fake.pulled_out
            command = [*command, "-N", fake.word]
        return real(command, **options)

    fake.word, fake.pulled_out = WORD, None
    monkeypatch.setattr(program.subprocess, "run", typed)
    return fake


@pytest.fixture
def sticks(tmp_path):
    made = [tmp_path / "one", tmp_path / "two"]
    for stick in made:
        stick.mkdir()
    return made


def only_mine(key: Path) -> None:
    """Windows' own ssh-keygen reads its list of who may open the file, not the mode."""
    key.chmod(0o600)
    if sys.platform == "win32":
        mine = f"{os.environ['USERNAME']}:F"
        command = ["icacls", str(key), "/inheritance:r", "/grant:r", mine]
        subprocess.run(command, check=True, capture_output=True)


@needs_ssh
def test_each_half_goes_where_it_belongs(github, sticks, capfd):
    program.make("example/app", sticks, program.Made())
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
    program.make("example/app", sticks, program.Made())
    for name, secret in github.secrets.items():
        key, paper = tmp_path / name, tmp_path / f"{name}.json"
        key.write_bytes(secret)
        only_mine(key)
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
        program.make("example/app", sticks, program.Made())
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
        (lambda g, s: (s[1] / "juristid-publish-live-spare.pub").touch(), "holds a spare key"),
        (lambda g, s: s[1].rmdir(), "is not there"),
        (lambda g, s: g.drives.update(two=1), "the same drive"),
        (lambda g, s: g.drives.update(two=0), "a drive of this computer"),
        (lambda g, s: g.drives.update(one=0), "a drive of this computer"),
        (lambda g, s: program.SIGNERS.touch(), "lists keys already"),
    ],
)
def test_it_stops_before_it_makes_anything(github, sticks, change, says):
    change(github, sticks)
    before = dict(github.secrets)
    with pytest.raises(program.Stopped, match=says):
        program.make("example/app", sticks, program.Made())
    assert github.secrets == before
    assert not list(sticks[0].iterdir())


def test_one_folder_is_not_two_sticks_and_a_folder_here_is_no_stick(tmp_path):
    """By the real drives: this folder is on the computer."""
    with pytest.raises(program.Stopped, match="a drive of this computer"):
        program.check_sticks([tmp_path])


@needs_ssh
def test_the_key_a_real_child_receives_still_signs(monkeypatch, tmp_path):
    """The bytes, not a stand-in's word for them: on Windows a text would arrive with CRLF.

    gh cuts the line ends off the end, and the workflow writes one back.
    """
    child, got = tmp_path / "child.py", tmp_path / "got"
    child.write_text(
        f"import pathlib, sys\npathlib.Path({str(got)!r}).write_bytes(sys.stdin.buffer.read())\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(program, "GH", (sys.executable, str(child)))
    public = program.key_for_github("example/app", "release-test", program.Made())
    received = got.read_bytes()
    assert b"\r" not in received
    assert received.startswith(b"-----BEGIN OPENSSH PRIVATE KEY-----\n")

    workflow = (ROOT / ".github" / "workflows" / "sign-release.yml").read_text(encoding="utf-8")
    assert """printf '%s\\n' "$KEY" >"$key\"""" in workflow
    key, paper, kind = tmp_path / "key", tmp_path / "paper", "juristid-release-test"
    key.write_bytes(received.rstrip(b"\r\n") + b"\n")
    only_mine(key)
    paper.write_bytes(b"{}")
    signers = tmp_path / "signers"
    signers.write_text(program.signer(kind, public, kind), encoding="ascii", newline="\n")
    sign = ["ssh-keygen", "-q", "-Y", "sign", "-f", str(key), "-n", kind, str(paper)]
    subprocess.run(sign, check=True, capture_output=True)
    verify = ["ssh-keygen", "-Y", "verify", "-f", str(signers), "-I", kind, "-n", kind]
    subprocess.run([*verify, "-s", f"{paper}.sig"], input=b"{}", check=True, capture_output=True)


@needs_ssh
def test_stopped_halfway_it_says_what_to_delete(github, sticks, capsys):
    github.refused.add("release-live")
    assert program.main([str(s) for s in sticks]) == 1
    said = capsys.readouterr().out
    assert "STOPPED: 500" in said and "Delete all of this" in said
    for stick in sticks:
        for principal in program.SPARES:
            assert f"the file {stick / f'{principal}-spare'}\n" in said
            assert f"the file {stick / f'{principal}-spare.pub'}\n" in said
    for name in ("release-test", "release-live"):
        assert f"gh secret delete {program.SECRET} --repo example/app --env {name}" in said
    assert not program.SIGNERS.exists()

    # What it names is all there is: with it gone, the next run goes through.
    for line in said.splitlines():
        if line.startswith("  - the file "):
            Path(line.removeprefix("  - the file ")).unlink()
    github.secrets.clear()
    github.refused.clear()
    assert program.main([str(s) for s in sticks]) == 0


@needs_ssh
def test_a_copy_that_fails_names_the_spare_that_was_made(github, sticks, capsys, monkeypatch):
    def full(source, target):
        raise OSError(28, "No space left on device", str(target))

    monkeypatch.setattr(program.shutil, "copyfile", full)
    assert program.main([str(s) for s in sticks]) == 1
    said = capsys.readouterr().out
    assert "STOPPED:" in said and "No space left" in said
    assert f"the file {sticks[0] / 'juristid-release-live-spare'}\n" in said
    assert str(sticks[1]) not in said.split("Delete all of this")[1]
    assert not github.secrets


@needs_ssh
def test_a_list_written_halfway_is_named_too(github, sticks, capsys, monkeypatch):
    class Full(type(program.SIGNERS)):
        def write_text(self, text, **options):
            super().write_text(text[:20], **options)
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(program, "SIGNERS", Full(program.SIGNERS))
    assert program.main([str(s) for s in sticks]) == 1
    assert f"the file {program.SIGNERS}\n" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("error", "says"),
    [
        (OSError(5, "Input/output error"), "Input/output error"),
        (KeyboardInterrupt(), "KeyboardInterrupt"),
        (ValueError("something private"), "ValueError"),
    ],
)
def test_an_unexpected_error_ends_with_the_same_message(github, sticks, capsys, error, says):
    github.pulled_out = error
    assert program.main([str(s) for s in sticks]) == 1
    said = capsys.readouterr()
    assert "STOPPED: " in said.out and says in said.out and "Nothing was made." in said.out
    assert "Traceback" not in said.out + said.err and "something private" not in said.out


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
