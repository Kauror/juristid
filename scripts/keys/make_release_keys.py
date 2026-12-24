"""Make the release signing keys, once, on the product owner's computer (docs/adr/0276, 0277).

    python scripts/keys/make_release_keys.py STICK [SECOND_STICK]

What it makes, and where each private half goes:

* the test server's key and the live key: made in memory and handed straight to GitHub, each to
  its own environment (``release-test``, ``release-live``). They are never written to this computer;
* a spare of the live key and a spare of the publishing key: written by ``ssh-keygen`` straight to
  the stick, locked with a passphrase that ``ssh-keygen`` asks for itself, and copied to the second.

A spare is a key of its own that the servers believe too, not a copy of the key in use.
The publishing key in use is made on the test server (``juristid-publishing-keys.sh``).

The public halves go to ``deploy/release-signers``, for a pull request. Nothing secret is printed.

It stops before it makes anything when an environment is missing, may be used by another branch
than main, or holds a key already; when a stick holds a spare already; and when the sticks are one
drive, or a drive of this computer. When it stops later, it says what it had made and what to
delete before it is run again: a key whose public half was never saved is of no use to anybody.
"""

# ruff: noqa: S603, S607 — fixed programs, found on the PATH; the arguments are ours
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

SIGNERS = Path(__file__).resolve().parents[2] / "deploy" / "release-signers"
SECRET = "RELEASE_SIGNING_KEY"  # noqa: S105 — the name GitHub keeps it under
CLASSES = ("test", "live")
SPARES = ("juristid-release-live", "juristid-publish-live")
GH = ("gh",)


class Stopped(Exception):
    """Something is not as it should be; the message says what."""


class Made:
    """What exists that did not before, for the message when it stops halfway."""

    def __init__(self) -> None:
        self.files: list[Path] = []
        self.environments: list[str] = []

    def told(self, repository: str) -> list[str]:
        lines = []
        for path in self.files:
            try:
                gone = path.parent.is_dir() and not path.exists()
            except OSError:
                gone = False
            if not gone:
                lines.append(f"the file {path}")
        for name in self.environments:
            lines.append(
                f"the secret {SECRET} of the environment {name}, if it is there:\n"
                f"      gh secret delete {SECRET} --repo {repository} --env {name}"
            )
        return lines


def gh(*arguments: str, given: bytes | None = None) -> str:
    """Bytes in, never text: Python turns every line end of a text into CRLF on Windows, and
    OpenSSH does not read such a key."""
    done = subprocess.run([*GH, *arguments], input=given, capture_output=True)
    if done.returncode:
        said = done.stderr.decode("utf-8", "replace").strip()
        raise Stopped(f"GitHub said no to `gh {' '.join(arguments[:2])}`: {said}")
    return done.stdout.decode("utf-8")


def drive(path: Path) -> int:
    return path.stat().st_dev


def check_sticks(sticks: list[Path]) -> None:
    """Each is a drive of its own and none is this computer's, and none holds a spare."""
    system = Path(os.environ.get("SystemDrive", "C:") + "\\") if os.name == "nt" else Path("/")
    computer = {drive(own) for own in (system, Path.home(), Path(__file__).resolve().parent)}
    seen: set[int] = set()
    for stick in sticks:
        if not stick.is_dir():
            raise Stopped(f"{stick} is not there")
        if drive(stick) in computer:
            raise Stopped(f"{stick} is on a drive of this computer, not on a stick")
        if drive(stick) in seen:
            raise Stopped(f"{stick} is the same drive as the other stick")
        seen.add(drive(stick))
        for principal in SPARES:
            path = stick / f"{principal}-spare"
            if path.exists() or path.with_suffix(".pub").exists():
                raise Stopped(f"{stick} holds a spare key already")


def check_environment(repository: str, name: str) -> None:
    """Only main may use it, and it holds no key yet."""
    try:
        found = json.loads(gh("api", f"repos/{repository}/environments/{name}"))
    except Stopped as error:
        raise Stopped(f"the environment {name} is not there ({error})") from error
    policy = found.get("deployment_branch_policy") or {}
    if not policy.get("custom_branch_policies"):
        raise Stopped(f"the environment {name} is open to other branches than main")
    listed = json.loads(
        gh("api", f"repos/{repository}/environments/{name}/deployment-branch-policies")
    )
    if [(p["name"], p.get("type", "branch")) for p in listed["branch_policies"]] != [
        ("main", "branch")
    ]:
        raise Stopped(f"the environment {name} is open to other branches than main")
    held = json.loads(gh("api", f"repos/{repository}/environments/{name}/secrets"))
    if any(secret["name"] == SECRET for secret in held["secrets"]):
        raise Stopped(f"the environment {name} holds a key already")


def signer(principal: str, public: str, comment: str) -> str:
    kind, value = public.split()[:2]
    return f'{principal} namespaces="{principal}" {kind} {value} {comment}\n'


def key_for_github(repository: str, name: str, made: Made) -> str:
    """Make a key, give the private half to the environment, return the public half."""
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(Encoding.PEM, PrivateFormat.OpenSSH, NoEncryption())
    made.environments.append(name)  # before: a call that fails may have been carried out
    gh("secret", "set", SECRET, "--repo", repository, "--env", name, given=private)
    return key.public_key().public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH).decode()


def locked(path: Path) -> bool:
    """Whether a passphrase locks it, by the file itself.

    Not by letting ``ssh-keygen`` try an empty one: a stick's file system often has no permissions,
    ``ssh-keygen`` refuses any key there, and an unlocked key would pass for a locked one.
    """
    text = "".join(path.read_text(encoding="ascii").splitlines()[1:-1])
    start = b"openssh-key-v1\0"
    raw = base64.b64decode(text, validate=True)
    if not raw.startswith(start):
        raise Stopped(f"{path} is not a key this program knows")
    size = int.from_bytes(raw[len(start) : len(start) + 4], "big")
    return raw[len(start) + 4 : len(start) + 4 + size] != b"none"


def spare(path: Path, comment: str, made: Made) -> str:
    print(f"\nA spare key: {path}\nType its passphrase twice. Nothing shows while you type.")
    made.files += [path, path.with_suffix(".pub")]
    done = subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-a", "200", "-C", comment, "-f", str(path)]
    )
    if done.returncode:
        raise Stopped(f"no key was made at {path}")
    if not locked(path):
        path.unlink()
        path.with_suffix(".pub").unlink()
        raise Stopped("a spare key needs a passphrase")
    return path.with_suffix(".pub").read_text(encoding="ascii")


def make(repository: str, sticks: list[Path], made: Made) -> None:
    for name in CLASSES:
        check_environment(repository, f"release-{name}")
    check_sticks(sticks)
    if SIGNERS.exists():
        raise Stopped(f"{SIGNERS.name} lists keys already")

    # The spares first: a mistyped passphrase then leaves nothing at GitHub.
    lines = []
    for principal in SPARES:
        path = sticks[0] / f"{principal}-spare"
        lines.append(
            signer(principal, spare(path, f"{principal}-spare", made), f"{principal}-spare")
        )
        for other in sticks[1:]:
            for file in (path, path.with_suffix(".pub")):
                made.files.append(other / file.name)
                shutil.copyfile(file, other / file.name)
                if (other / file.name).read_bytes() != file.read_bytes():
                    raise Stopped(f"the copy on {other} differs")
    for name in CLASSES:
        principal = f"juristid-release-{name}"
        lines.append(
            signer(principal, key_for_github(repository, f"release-{name}", made), principal)
        )
    made.files.append(SIGNERS)
    SIGNERS.write_text("".join(sorted(lines)), encoding="ascii", newline="\n")


def main(arguments: list[str]) -> int:
    if len(arguments) not in (1, 2):
        print(__doc__)
        return 64
    repository, made = "", Made()
    try:
        for name in (GH[0], "ssh-keygen"):
            if not shutil.which(name):
                raise Stopped(f"{name} is not installed here")
        repository = gh("repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner").strip()
        make(repository, [Path(a) for a in arguments], made)
    except (Exception, KeyboardInterrupt) as error:
        # A stick pulled out, a full disk, Ctrl-C: the same plain message as any other stop. Of an
        # error nobody expected only the kind: its text could hold what was being worked on.
        expected = isinstance(error, Stopped | OSError)
        print(f"\nSTOPPED: {error if expected else type(error).__name__}")
        left = made.told(repository)
        if left:
            print("\nIt had begun. Delete all of this before you run it again:")
            print("\n".join(f"  - {line}" for line in left))
        else:
            print("Nothing was made.")
        return 1
    print(f"\nDone. The public halves are in {SIGNERS}. Their fingerprints, for your paper:")
    for line in SIGNERS.read_text(encoding="ascii").splitlines():
        subprocess.run(["ssh-keygen", "-lf", "-"], input=line.split(maxsplit=2)[2].encode())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
