"""GitHub writes and signs a release (.github/workflows/sign-release.yml, docs/adr/0276)."""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil
import subprocess
from typing import Any

import pytest
import yaml

from scripts.ci import release_json

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "sign-release.yml"
BASH = shutil.which("bash") or "bash"
GIT = shutil.which("git") or "git"
PROOF = ".github/workflows/previous-on-new-schema.yml"
NOTES = "docs/release-notes/uuendused.toml"


@pytest.fixture(scope="module")
def jobs() -> dict[str, Any]:
    return dict(yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"])


def uses(job: dict[str, Any], action: str) -> bool:
    return any(str(step.get("uses", "")).startswith(action) for step in job["steps"])


def test_only_a_person_starts_it():
    text = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    # YAML reads the key `on` as true.
    assert list(text[True]) == ["workflow_dispatch"]
    assert text["permissions"] == {}


def test_nobody_types_a_name_or_a_data_step():
    """Whoever can start workflows would otherwise choose what a live server runs (ADR 0280)."""
    text = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert set(text[True]["workflow_dispatch"]["inputs"]) == {"image_run", "follows"}


def test_what_this_commit_says_could_be_signed():
    _, steps = release_json.said((ROOT / "deploy" / "release.toml").read_text(encoding="utf-8"))
    for command, *_ in steps:
        assert list(ROOT.glob(f"app/*/management/commands/{command}.py")), command


@pytest.mark.parametrize(
    "text",
    [
        "",
        'version = "200"',
        'version = "r200"\nmore = 1',
        'version = "r200"\n[data_steps]\nr199 = [["data_step_x"]]',
        'version = "r200"\n[data_steps]\nr200 = [["flush", "--no-input"]]',
        'version = "r200"\n[data_steps]\nr200 = "data_step_x"',
        'version = "r200"\ndata_steps = [["data_step_x"]]',
        "version =",
    ],
)
def test_a_release_file_that_cannot_be_right_is_refused(text):
    with pytest.raises(release_json.ReleaseError):
        release_json.said(text)


def test_the_job_with_a_key_runs_nothing_of_ours(jobs):
    """Code that somebody merged must not be able to read a key."""
    assert "secrets." not in json.dumps({k: v for k, v in jobs.items() if k != "sign"})
    sign = jobs["sign"]
    assert not uses(sign, "actions/checkout") and sign["permissions"] == {}
    assert sign["environment"] == "release-${{ matrix.class }}"
    scripts = " ".join(str(step.get("run", "")) for step in sign["steps"])
    assert "scripts/" not in scripts and "python" not in scripts


def test_only_the_last_job_can_write_and_it_waits_for_the_signatures(jobs):
    writers = [name for name, job in jobs.items() if "write" in str(job["permissions"])]
    assert writers == ["publish"]
    assert set(jobs["publish"]["needs"]) == {"prepare", "sign"}


def test_the_tag_it_makes_is_the_one_an_updater_looks_for(jobs):
    text = str(jobs["publish"]["steps"][-1]["run"])
    assert 'gh release create "test-$SEQUENCE"' in text
    assert '"live-$SEQUENCE"' not in text


def test_the_tag_stands_where_github_lets_a_workflow_put_it(jobs):
    """A commit whose workflow files differ from main's is refused to this token."""
    assert "--target main" in str(jobs["publish"]["steps"][-1]["run"])


# -- what was released before, when a key has been replaced ----------------------------------------


class Keys:
    def __init__(self, tmp: pathlib.Path) -> None:
        self.tmp = tmp
        (tmp / "history").write_text("# nothing yet\n")
        (tmp / "signers").write_text("")

    def keygen(self, *args: str) -> None:
        tool = shutil.which("ssh-keygen") or "ssh-keygen"
        subprocess.run([tool, *args], cwd=self.tmp, check=True, capture_output=True, text=True)  # noqa: S603

    def signed(self, tag: str, key: str) -> None:
        if not (self.tmp / key).exists():
            self.keygen("-q", "-t", "ed25519", "-N", "", "-f", key)
        (self.tmp / tag).write_text(f"the document of {tag}\n", newline="\n")
        self.keygen("-q", "-Y", "sign", "-f", key, "-n", "juristid-release-test", tag)

    def believe(self, *keys: str) -> None:
        lines = [
            f"juristid-release-test {(self.tmp / f'{key}.pub').read_text().strip()}\n"
            for key in keys
        ]
        (self.tmp / "signers").write_text("".join(lines), newline="\n")

    def name(self, tag: str) -> None:
        sha = hashlib.sha256((self.tmp / tag).read_bytes()).hexdigest()
        with (self.tmp / "history").open("a", newline="\n") as history:
            history.write(f"{tag} test {sha}  # exposed\n")

    def ours(self, tag: str, kind: str = "test") -> bool:
        script = (ROOT / "scripts" / "ci" / "earlier_release.sh").as_posix()
        args = [BASH, script, tag, kind, tag, f"{tag}.sig", "signers", "history"]
        done = subprocess.run(args, cwd=self.tmp, capture_output=True, text=True)  # noqa: S603
        return done.returncode == 0


def test_a_replaced_key_leaves_the_history_and_can_add_nothing_to_it(tmp_path):
    keys = Keys(tmp_path)
    keys.signed("test-2", "exposed")
    keys.signed("test-4", "spare")
    keys.believe("exposed", "spare")
    assert keys.ours("test-2") and keys.ours("test-4")

    keys.believe("spare")
    assert keys.ours("test-4") and not keys.ours("test-2")
    keys.name("test-2")
    assert keys.ours("test-2") and not keys.ours("test-2", "live")

    # Whoever has the old key signs something new, or changes what is named.
    keys.signed("test-6", "exposed")
    assert not keys.ours("test-6")
    (tmp_path / "test-2").write_text("another document\n", newline="\n")
    assert not keys.ours("test-2")


# -- the documents, written from a real history --------------------------------------------------


def git(repo: pathlib.Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.org"]
    done = subprocess.run(  # noqa: S603
        [GIT, *who, *args], cwd=repo, check=True, capture_output=True, text=True, encoding="utf-8"
    )
    return done.stdout.strip()


class Release:
    """A repository of three versions, and what the workflow fetches before writing."""

    def __init__(self, tmp: pathlib.Path) -> None:
        self.repo, self.dir = tmp / "repo", tmp / "work"
        shutil.copytree(ROOT / "scripts" / "ci", self.repo / "scripts" / "ci")
        git(self.repo, "init", "-q")
        self.versions = [self.commit(1, 1, ["Esimene."]), self.commit(2, 1, ["Teine.", "Esimene."])]
        self.versions.append(self.commit(3, 2, ["Kolmas.", "Teine.", "Esimene."]))
        for name in ("image", "migrations", "documents/test", "documents/live"):
            (self.dir / name).mkdir(parents=True)
        for count, version in enumerate(self.versions, start=1):
            names = [f"core.000{n}_x" for n in range(1, count + 1)]
            (self.dir / "migrations" / f"{version}.txt").write_text("\n".join(names))
        (self.dir / "taken").write_text("")
        (self.dir / "proofs.json").write_text("[]")

    def commit(self, number: int, index: int, lines: list[str], **more: str) -> str:
        files = {
            "deploy/release.toml": f'version = "r{number}"\n{more.pop("steps", "")}',
            NOTES: f"[[day]]\ndate = 2026-12-24\nchanges = {json.dumps(lines)}\n",
            "app/search/models.py": f'INDEX_VERSION = "{index}"\n',
            "scripts/deploy/HOST_VERSION": "3\n",
            "number": str(number),
            **more,
        }
        for name, text in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text, encoding="utf-8", newline="\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", str(number))
        return git(self.repo, "rev-parse", "HEAD")

    def more(self, **more: str) -> None:
        """One version after the others, that says something of itself."""
        number = len(self.versions) + 1
        self.versions.append(self.commit(number, 2, ["Neljas."], **more))
        names = "\n".join(f"core.000{n}_x" for n in range(1, number + 1))
        (self.dir / "migrations" / f"{self.versions[-1]}.txt").write_text(names)

    def write(self, version: int, follows: list[int], *, ok: bool = True) -> str:
        target = self.versions[version]
        image = "sha256:" + "a" * 64
        archive = f"juristid-main-web-{target[:12]}.tar.gz"
        same = ("image_id", "scanned_image_id", "runtime_checked_image_id", "archive_image_id")
        manifest = {
            "revision": target,
            **dict.fromkeys(same, image),
            "image_tag": f"juristid-main-web:{target[:12]}",
            "archive": archive,
            "archive_sha256": "b" * 64,
            "archive_bytes": "123",
            "runtime_check": "PASS",
            "image_scan": "PASS",
            "image_scan_fixable_high_critical": "0",
            "search_rebuild_required": "NO",
        }
        (self.dir / "image" / f"release-manifest-{target[:12]}.txt").write_text(
            "".join(f"{key}: {value}\n" for key, value in manifest.items())
        )
        shutil.rmtree(self.dir / "out", ignore_errors=True)
        (self.dir / "index").unlink(missing_ok=True)
        done = subprocess.run(  # noqa: S603
            [BASH, "scripts/ci/write_release.sh", self.dir.as_posix()],
            cwd=self.repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={
                **os.environ,
                "TARGET": target,
                "SHORT": target[:12],
                "FOLLOWS": " ".join(self.versions[v] for v in follows),
                # What was typed before counts for nothing.
                "VERSION": "r666",
                "DATA_STEPS": '[["data_step_typed"]]',
            },
        )
        assert (done.returncode == 0) is ok, done.stdout + done.stderr
        return done.stdout + done.stderr

    def out(self, name: str) -> dict[str, Any]:
        return release_json.load(self.dir / "out" / f"{name}.json")

    def released(self, sequence: int) -> None:
        for kind in ("test", "live"):
            shutil.copy(
                self.dir / "out" / f"{kind}-release.json",
                self.dir / "documents" / kind / f"test-{sequence}.json",
            )
        with (self.dir / "taken").open("a") as taken:
            taken.write(f"test-{sequence}\n")

    def prove(self, target: int, previous: int) -> None:
        run = {
            "display_title": f"Previous {self.versions[previous]} on the new database",
            "path": PROOF,
            "event": "workflow_dispatch",
            "head_branch": "main",
            "head_sha": self.versions[target],
            "conclusion": "success",
        }
        (self.dir / "proofs.json").write_text(json.dumps([run]))


@pytest.fixture
def release(tmp_path) -> Release:
    if shutil.which("jq") is None or shutil.which("python3") is None:
        pytest.skip("needs jq and python3, as the runner has")
    return Release(tmp_path)


def test_the_two_servers_get_the_same_release(release):
    said = release.write(1, [0])
    test, live = release.out("test-release"), release.out("live-release")
    assert (test.pop("key_class"), live.pop("key_class")) == ("test", "live")
    assert test == live
    assert (test["sequence"], test["host_version"]) == (2, 3)
    assert (test["version"], test["data_steps"]) == ("r2", [])
    assert test["migrations"] == ["core.0002_x"]
    assert [entry["lines"] for entry in test["changes"]] == [["Teine."]]
    assert "no signed release before" in said
    assert len(list((release.dir / "out").iterdir())) == 2


def test_changed_files_of_the_server_raise_their_version_or_nothing_is_signed(release):
    """An updater never changes its own files; it only compares the number (ADR 0287)."""
    script = "scripts/deploy/juristid-backup.sh"
    release.more(**{script: "echo new\n", "docs/adr/x.md": "x"})
    said = release.write(3, [2], ok=False)
    assert "scripts/deploy/HOST_VERSION is still 3" in said and script in said
    release.more(**{script: "echo new\n", "scripts/deploy/HOST_VERSION": "4\n"})
    release.write(4, [2])
    assert release.out("live-release")["host_version"] == 4


def test_prose_beside_the_servers_files_raises_nothing(release):
    release.more(**{"deploy/unraid-main/README.md": "words\n"})
    release.write(3, [2])


def test_the_next_one_has_its_way_back_when_it_is_proved(release):
    release.write(1, [0])
    release.released(2)
    said = release.write(2, [1])
    assert "not proven on the new schema" in said
    assert (
        f"NOT PROVED: previous-on-new-schema.yml has not passed on main for {release.versions[2]}"
        in (said)
    )
    assert "cannot be installed at night, and there is no way back" in said
    assert not (release.dir / "out" / "live-return.json").exists()

    release.prove(2, 1)
    assert "NOT PROVED" not in release.write(2, [1])
    new, back = release.out("live-release"), release.out("live-return")
    assert (new["sequence"], back["sequence"]) == (4, 5)
    assert [entry["lines"] for entry in new["changes"]] == [["Kolmas."], ["Teine."]]
    assert back["is_return"] and back["revision"] == release.versions[1]
    assert back["follows"] == [release.versions[2]]
    # The index differs from version 2's, whatever the manifest compared.
    assert new["search_rebuild"] and back["search_rebuild"]


STEP = "[data_steps]\nr{0} = [['data_step_fill', '--year=2026']]\n"
COMMAND = "app/core/management/commands/data_step_fill.py"


def test_a_data_step_is_signed_only_when_the_commit_has_it(release):
    release.more(steps=STEP.format(4), **{COMMAND: "# fills\n"})
    # What lies in the folder beside the commit is not read.
    (release.repo / "deploy" / "release.toml").write_text(
        'version = "r9"\n[data_steps]\nr9 = [["data_step_other"]]\n', encoding="utf-8"
    )
    release.write(3, [0])
    for name in ("test-release", "live-release"):
        assert release.out(name)["version"] == "r4"
        assert release.out(name)["data_steps"] == [["data_step_fill", "--year=2026"]]


@pytest.mark.parametrize(
    ("steps", "said"),
    [
        (STEP.format(4), "has no command data_step_fill"),
        ("[data_steps]\nr4 = [['flush', '--no-input']]\n", "release.toml: data_steps"),
    ],
)
def test_a_step_that_is_no_data_step_of_the_commit_is_refused(release, steps, said):
    release.more(steps=steps)
    assert said in release.write(3, [0], ok=False)
    assert not (release.dir / "out").exists()


def test_a_name_is_used_once(release):
    release.write(1, [0])
    release.released(2)
    release.more(**{"deploy/release.toml": 'version = "r2"\n'})
    assert "r2 is the name of an earlier release" in release.write(3, [1], ok=False)


def test_a_refused_plan_writes_nothing(release):
    release.more(steps=STEP.format(4), **{COMMAND: "# fills\n"})
    release.write(3, [2])
    release.released(2)
    release.more()
    said = release.write(4, [3, 0], ok=False)
    assert "would skip the data steps" in said
    assert not (release.dir / "out").exists()
