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
than main, or holds a key already, and when a stick holds a spare already.
"""

# ruff: noqa: S603, S607 — fixed programs, found on the PATH; the arguments are ours
from __future__ import annotations

import base64
import json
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


class Stopped(Exception):
    """Something is not as it should be; the message says what."""


def gh(*arguments: str, given: str | None = None) -> str:
    done = subprocess.run(["gh", *arguments], input=given, capture_output=True, text=True)
    if done.returncode:
        raise Stopped(f"GitHub said no to `gh {' '.join(arguments[:2])}`: {done.stderr.strip()}")
    return done.stdout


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


def key_for_github(repository: str, name: str) -> str:
    """Make a key, give the private half to the environment, return the public half."""
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(Encoding.PEM, PrivateFormat.OpenSSH, NoEncryption()).decode()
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


def spare(path: Path, comment: str) -> str:
    print(f"\nA spare key: {path}\nType its passphrase twice. Nothing shows while you type.")
    made = subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-a", "200", "-C", comment, "-f", str(path)]
    )
    if made.returncode:
        raise Stopped(f"no key was made at {path}")
    if not locked(path):
        path.unlink()
        path.with_suffix(".pub").unlink()
        raise Stopped("a spare key needs a passphrase")
    return path.with_suffix(".pub").read_text(encoding="ascii")


def make(repository: str, sticks: list[Path]) -> None:
    for name in CLASSES:
        check_environment(repository, f"release-{name}")
    for stick in sticks:
        if not stick.is_dir():
            raise Stopped(f"{stick} is not there")
        for principal in SPARES:
            if (stick / f"{principal}-spare").exists():
                raise Stopped(f"{stick} holds a spare key already")
    if SIGNERS.exists():
        raise Stopped(f"{SIGNERS.name} lists keys already")

    # The spares first: a mistyped passphrase then leaves nothing at GitHub.
    lines = []
    for principal in SPARES:
        path = sticks[0] / f"{principal}-spare"
        lines.append(signer(principal, spare(path, f"{principal}-spare"), f"{principal}-spare"))
        for other in sticks[1:]:
            for file in (path, path.with_suffix(".pub")):
                shutil.copyfile(file, other / file.name)
                if (other / file.name).read_bytes() != file.read_bytes():
                    raise Stopped(f"the copy on {other} differs")
    for name in CLASSES:
        principal = f"juristid-release-{name}"
        lines.append(signer(principal, key_for_github(repository, f"release-{name}"), principal))
    SIGNERS.write_text("".join(sorted(lines)), encoding="ascii", newline="\n")


def main(arguments: list[str]) -> int:
    if len(arguments) not in (1, 2):
        print(__doc__)
        return 64
    try:
        repository = gh("repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner").strip()
        make(repository, [Path(a) for a in arguments])
    except Stopped as error:
        print(f"\nSTOPPED: {error}")
        return 1
    print(f"\nDone. The public halves are in {SIGNERS}. Their fingerprints, for your paper:")
    for line in SIGNERS.read_text(encoding="ascii").splitlines():
        subprocess.run(["ssh-keygen", "-lf", "-"], input=line.split(maxsplit=2)[2], text=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
