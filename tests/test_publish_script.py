"""`scripts/deploy/juristid-publish.sh` and GitHub's half of it (docs/adr/0280).

A test server on which version r200 was just installed, with a fake Docker, app and GitHub. The
keys, the app's encryption and both signatures are real, and so is a live server's check at the end.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.version_update import publishing
from tests.test_nightly_cycle_script import FAKE_FLOCK
from tests.test_release_json import ARCHIVE, KEYGEN, NEW, OLD, ROOT, _doc, _raw, needs_tools, sign
from tests.test_update_script import BASH, NOON, _write

pytestmark = needs_tools

ID = "01940000-0000-7000-8000-000000000001"
WORD = "õun ja  kolm “pirni” $(id)"
DOCKER_ID = "sha256:" + "e" * 64
TOKEN = "github_pat_" + "x" * 40

# `containers`: id|image; `inspect`: what Docker says of each. The app: `request` waits, `sealed` is
# handed out once, `heard` is what it was told, `offer.json` the last offer.
FAKE_DOCKER = r"""#!/usr/bin/env bash
cd "$FAKE_DIR" || exit 99
case "$1" in
  ps) case "$*" in *service=web*) echo web-id ;; *service=db*) echo db-id ;; *) cat containers ;; esac ;;
  inspect) cat inspect ;;
  exec) shift; [ "$1" != -i ] || shift; id="$1"; shift
    if [ "$id" = db-id ]; then [ -e request ] && echo 1 || echo 0; exit 0; fi
    [ ! -e app-gone ] || exit 1
    [ "$2" != -c ] || { [ ! -e sick ]; exit; }
    shift 3; verb="$1"; shift
    case "$verb" in
      publishing) cat > offer.json; echo "offer $(jq -r '"\(.offer.sequence // "-") live \(.published.sequence // "-")"' offer.json)" >> heard ;;
      publish-due) if [ -e request ]; then cat request; else echo NOTHING; fi ;;
      publish-take) [ ! -e cancelled ] || { rm request; exit 3; }; cat sealed; rm request
        [ ! -e die-take ] || { rm die-take; kill -9 "$(cat runner)"; } ;;
      publish-result) echo "$2 ${4:-}" >> heard ;;
    esac ;;
esac
"""  # noqa: E501
# A request with a token starts the workflow; without one, files from `web` and the tag `live-<n>`.
FAKE_CURL = r"""#!/usr/bin/env bash
cd "$FAKE_DIR" || exit 99
url="${*: -1}" out="" body="" config=""
echo "$*" >> commands
while [ "$#" -gt 1 ]; do case "$1" in
  --output) out="$2"; shift ;; --data-binary) body="${2#@}"; shift ;; --config) config="$(cat "$2")"; shift ;; esac; shift; done
[ ! -e offline ] || exit 6
case "$url" in
  */dispatches) echo "$config" > authorization; cp "$body" dispatched.json ;;
  https://api.github.com/repos/koda/juristid/releases/tags/live-*)
    file="tag-${url##*/}"; if [ -e "$file" ]; then cp "$file" "$out"; printf 200; else echo '{}' > "$out"; printf 404; fi ;;
  https://github.com/koda/juristid/releases/download/*) cp "web/${url#*/download/}" "$out" ;;
  *) exit 22 ;;
esac
"""  # noqa: E501
# GitHub's own tool, over the folder `web`.
FAKE_GH = r"""#!/usr/bin/env bash
cd "$FAKE_DIR/web" || exit 99
case "$1 $2" in
  "api --paginate")
    for tag in *; do jq -n --arg t "$tag" '{tag_name: $t, draft: false, assets: ($ARGS.positional | map({name: .}))}' --args $(ls "$tag"); done |
      jq -s . | jq -r "$5" ;;
  "release download") tag="$3" dir="$5"; shift 5; mkdir -p "$dir"
    [ "$#" -gt 0 ] || { cp "$tag"/* "$dir"; exit; }
    while [ "$#" -gt 0 ]; do cp "$tag"/$2 "$dir"; shift 2; done ;;
  "release create") tag="$3"; [ ! -e "$tag" ] || exit 1; mkdir "$tag"; shift 3
    for file in "$@"; do [ ! -f "$file" ] || cp "$file" "$tag"; done; echo "$tag" >> ../created ;;
  "release delete") rm -r "$3" ;;
  *) exit 98 ;;
esac
"""  # noqa: E501


def _key(path: Path, word: str = "") -> str:
    subprocess.run(  # noqa: S603
        [str(KEYGEN), "-q", "-t", "ed25519", "-N", word, "-C", "t", "-f", str(path)], check=True
    )
    path.chmod(0o600)
    return path.with_suffix(".pub").read_text(encoding="utf-8")


class TestServer:
    __test__ = False

    def __init__(self, root: Path, sealing: str) -> None:
        self.root, self.now = root, NOON
        self.memory = "/dev/shm"  # noqa: S108
        self.fake, self.data = root / "fake", root / "data"
        self.state = self.data / "update"
        _write(root / "bin" / "docker", FAKE_DOCKER, run=True)
        _write(root / "bin" / "curl", FAKE_CURL, run=True)
        _write(root / "bin" / "gh", FAKE_GH, run=True)
        _write(root / "bin" / "flock", FAKE_FLOCK, run=True)
        _write(self.data / "config" / "juristid.env", "JURISTID_INSTANCE_ROLE=test\n")
        signers = ""
        for name, word in (("release-test", ""), ("release-live", ""), ("publish-live", WORD)):
            full = f"juristid-{name}"
            signers += f'{full} namespaces="{full}" {_key(root / name, word)}'
        _write(root / "signers", signers)
        _write(root / "sealing.pem", sealing)
        _write(root / "token", TOKEN + "\n")
        for name in ("sealing.pem", "token"):
            (root / name).chmod(0o600)
        self.settings()
        _write(self.fake / "containers", f"c1|juristid-main-web:{NEW[:12]}\nc2|postgres:18\n")
        self.put("inspect", f"{DOCKER_ID}|0|running\n")
        self.installed()
        self.releases: list[dict[str, Any]] = []
        self.upload()

    def settings(self, **change: str) -> None:
        values = {
            "UPDATE_KEY_CLASS": "test",
            "UPDATE_SIGNERS_FILE": str(self.root / "signers"),
            "UPDATE_DATA_ROOT": str(self.data),
            "UPDATE_REPOSITORY": "koda/juristid",
            "UPDATE_PUBLISH_KEY_FILE": str(self.root / "publish-live"),
            "UPDATE_PUBLISH_SEALING_KEY_FILE": str(self.root / "sealing.pem"),
            "UPDATE_PUBLISH_TOKEN_FILE": str(self.root / "token"),
            **change,
        }
        _write(self.root / "update.env", "".join(f"{k}={v}\n" for k, v in values.items()))

    def installed(self, sequence: int = 6) -> None:
        _write(
            self.state / "installed",
            f"SEQUENCE={sequence}\nREVISION={NEW}\nVERSION=r200\nPREVIOUS_TAG={OLD[:12]}\n"
            f"INSTALLED_AT=2026-12-25T11:00:00Z\nIMAGE_ID={DOCKER_ID}\n",
        )
        done = f"2026-12-25T11:00:00Z r200 sequence={sequence} result=installed step=\n"
        _write(self.state / "history.log", done)

    def put(self, name: str, text: str = "") -> None:
        _write(self.fake / name, text)

    def documents(self, tag: str, sequence: int, prefix: str = "", **change: Any) -> None:
        for kind in ("test", "live"):
            name = f"{kind}-return.json" if prefix else "release.json"
            if kind == "live" and not prefix:
                name = "live-release.json"
            path = self.fake / "web" / tag / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(_raw(_doc(key_class=kind, sequence=sequence, **change)))
            sign(self.root / f"release-{kind}", f"juristid-release-{kind}", path)

    def upload(self, sequence: int = 6, **change: Any) -> None:
        tag = f"test-{sequence}"
        self.documents(tag, sequence, **change)
        (self.fake / "web" / tag / f"juristid-main-web-{NEW[:12]}.tar.gz").write_bytes(ARCHIVE)
        self.listed(tag)

    def live(self, sequence: int, **change: Any) -> None:
        """A version that is published already."""
        path = self.fake / "web" / f"live-{sequence}" / "release.json"
        path.parent.mkdir()
        path.write_bytes(_raw(_doc(sequence=sequence, **change)))
        sign(self.root / "release-live", "juristid-release-live", path)
        self.listed(f"live-{sequence}")

    def listed(self, tag: str, at: str = "2026-12-25T10:00:00Z") -> None:
        """What the timer last read from GitHub."""
        self.releases.append({"tag_name": tag, "draft": False, "published_at": at})
        _write(self.state / "releases.json", json.dumps(self.releases))
        _write(self.state / "last-contact", str(self.now))

    @property
    def fingerprint(self) -> str:
        raw = (self.fake / "web" / "test-6" / "live-release.json").read_bytes()
        return hashlib.sha256(raw).hexdigest()

    def word(self) -> Any:
        return json.loads((self.fake / "offer.json").read_text(encoding="utf-8"))

    def offer(self) -> Any:
        return self.word()["offer"]

    def publish(self) -> None:
        """Pressed, signed, done by GitHub, and heard by the app."""
        self.press()
        self.minute()
        done = self.github()
        assert done.returncode == 0, done.stdout + done.stderr
        self.put("tag-live-6", '{"draft": false, "published_at": "2026-12-25T12:02:00Z"}')
        self.minute()
        assert self.heard()[-2:] == ["offer - live 6", "DONE "]

    def press(self, word: str = WORD, *, number: str = ID, kind: str = "PUBLISH", **change) -> None:
        """As the app does it: it encrypts with the key it was offered."""
        chosen = {"sequence": 6, "fingerprint": self.fingerprint, "urgent": "false", **change}
        self.put(
            "request",
            f"{ID} {kind} {chosen['sequence']} {chosen['fingerprint']} {chosen['urgent']}\n",
        )
        pem = (self.root / "sealing.pub").read_text(encoding="utf-8")
        self.put("sealed", publishing.seal(word, number, pem) if kind == "PUBLISH" else "")

    def run(self, *command: str) -> subprocess.CompletedProcess[str]:
        script = str(ROOT / "scripts" / "deploy" / "juristid-publish.sh")
        chosen = command or (script, "--config", str(self.root / "update.env"))
        return subprocess.run(  # noqa: S603
            # The shell writes its own number first, for the test that cuts the power.
            [BASH, "-c", 'echo $$ >"$FAKE_DIR/runner"; exec bash "$@"', "x", *chosen],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            env={
                **os.environ,
                "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
                "FAKE_DIR": str(self.fake),
                "JURISTID_MEMORY_DIR": self.memory,
                "JURISTID_UPDATE_NOW": str(self.now),
                "SIGNERS": str(self.root / "signers"),
                "GH_REPO": "koda/juristid",
            },
        )

    def minute(self) -> str:
        self.now += 60
        done = self.run()
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout + done.stderr

    def heard(self) -> list[str]:
        path = self.fake / "heard"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def github(self) -> subprocess.CompletedProcess[str]:
        """What publish-release.yml does with what it was sent."""
        inputs = json.loads((self.fake / "dispatched.json").read_text(encoding="utf-8"))["inputs"]
        script = str(ROOT / "scripts" / "ci" / "publish_release.sh")
        if inputs["action"] == "withdraw":
            return self.run(script, "withdraw", inputs["sequence"])
        for name in ("publication", "signature"):
            (self.root / name).write_text(inputs[name], encoding="utf-8", newline="\n")
        work = self.root / f"work-{self.now}"
        work.mkdir()
        papers = (str(self.root / "publication"), str(self.root / "signature"))
        return self.run(script, inputs["action"], inputs["sequence"], *papers, str(work))


@pytest.fixture(scope="module")
def sealing() -> str:
    openssl = shutil.which("openssl") or "openssl"
    made = [openssl, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072"]
    return subprocess.run(made, check=True, capture_output=True, text=True).stdout  # noqa: S603


@pytest.fixture
def server(tmp_path: Path, sealing: str) -> TestServer:
    made = TestServer(tmp_path, sealing)
    openssl = shutil.which("openssl") or "openssl"
    subprocess.run(  # noqa: S603
        [openssl, "pkey", "-in", "sealing.pem", "-pubout", "-out", "sealing.pub"],
        cwd=tmp_path,
        check=True,
    )
    return made


def test_a_version_is_published_from_the_page_to_a_live_server(server):
    server.minute()
    word = publishing._read(server.word())  # the app's own reader takes it
    assert word.offer and word.published is None
    offer = server.offer()
    assert offer["sequence"] == 6 and offer["fingerprint"] == server.fingerprint
    assert offer["changes"] == ["Otsing leiab ka lühendi järgi."]

    server.press(urgent="true")
    assert "GitHub was asked: PUBLISH 6" in server.minute()
    made = server.github()
    assert made.returncode == 0, made.stdout + made.stderr
    live = server.fake / "web" / "live-6"
    paper = json.loads((live / "publication.json").read_text(encoding="utf-8"))
    assert paper["urgent"] is True and paper["release_sha256"] == server.fingerprint
    assert {path.name for path in live.iterdir()} == {
        "release.json",
        "release.json.sig",
        "publication.json",
        "publication.json.sig",
        f"juristid-main-web-{NEW[:12]}.tar.gz",
    }

    server.put("tag-live-6", '{"draft": false, "published_at": "2026-12-25T12:02:00Z"}')
    server.minute()
    # The page shows it as published before it hears that it was done.
    assert server.heard() == ["offer 6 live -", "offer - live 6", "DONE "]
    published = publishing._read(server.word()).published
    assert published and published.fingerprint == server.fingerprint
    assert published.published_at.isoformat() == "2026-12-25T12:02:00+00:00"


def test_no_secret_is_left_behind_or_on_a_command_line(server):
    server.press()
    before = set(Path("/dev/shm").iterdir())  # noqa: S108
    out = server.minute()
    assert (server.fake / "dispatched.json").exists()
    assert set(Path("/dev/shm").iterdir()) == before  # noqa: S108
    commands = (server.fake / "commands").read_text(encoding="utf-8")
    assert TOKEN not in commands and WORD not in commands
    assert TOKEN in (server.fake / "authorization").read_text(encoding="utf-8")
    kept = [path for path in server.data.rglob("*") if path.is_file()]
    assert not [path for path in kept if WORD.encode() in path.read_bytes()]
    assert not [path for path in kept if TOKEN.encode() in path.read_bytes()]
    assert WORD not in out


def test_a_wrong_passphrase_signs_nothing(server):
    server.press("not it")
    server.minute()
    assert server.heard()[-1] == "FAILED PASSPHRASE"
    assert not (server.fake / "dispatched.json").exists()
    assert not list(server.state.rglob("publication.json.sig"))


def test_a_passphrase_typed_for_another_request_opens_nothing(server):
    server.press(number=ID[:-1] + "2")
    assert "another request" in server.minute()
    assert server.heard()[-1] == "FAILED "
    assert not (server.fake / "dispatched.json").exists()


def _journal(server):
    _write(server.state / "journal", "PHASE=migrating\n")


def _person(server):
    _write(server.state / "NEEDS-A-PERSON", "x\n")


def _paused(server):
    _write(server.state / "PAUSED", "")


def _went_back(server):
    with (server.state / "history.log").open("a", encoding="utf-8") as log:
        log.write("2026-12-25T11:30:00Z r202 sequence=8 result=rolled-back step=x\n")


def _return_offered(server):
    _write(server.state / "report", '{"offer": {"is_return": true}}')


def _other_image(server):
    server.put("inspect", f"sha256:{'f' * 64}|0|running\n")


def _restarted(server):
    server.put("inspect", f"{DOCKER_ID}|1|running\n")


def _nothing_runs(server):
    server.put("containers", "c2|postgres:18\n")


def _sick(server):
    server.put("sick")


def _by_hand(server):
    _write(server.state / "installed", f"SEQUENCE=0\nREVISION={NEW}\n")


def _not_signed(server):
    path = server.fake / "web" / "test-6" / "live-release.json"
    path.write_bytes(_raw(_doc(sequence=6, version="r666")))


def _signed_for_test_only(server):
    path = server.fake / "web" / "test-6" / "live-release.json"
    sign(server.root / "release-test", "juristid-release-live", path)


def _other_contents(server):
    path = server.fake / "web" / "test-6" / "live-release.json"
    other = _doc(sequence=6)
    path.write_bytes(_raw({**other, "image": {**other["image"], "id": "sha256:" + "9" * 64}}))
    sign(server.root / "release-live", "juristid-release-live", path)


def _newer_is_published(server):
    server.live(8)


@pytest.mark.parametrize(
    "fault",
    [
        _journal,
        _person,
        _paused,
        _went_back,
        _return_offered,
        _other_image,
        _restarted,
        _nothing_runs,
        _sick,
        _by_hand,
        _not_signed,
        _signed_for_test_only,
        _other_contents,
        _newer_is_published,
    ],
)
def test_what_does_not_pass_every_check_is_not_offered_or_signed(server, fault):
    fault(server)
    server.press()
    server.minute()
    assert server.offer() is None
    assert server.heard()[0].startswith("offer - ") and server.heard()[1:] == ["FAILED "]
    assert not (server.fake / "dispatched.json").exists()


@pytest.mark.parametrize("change", [{"sequence": 8}, {"fingerprint": "b" * 64}])
def test_the_request_cannot_name_another_version(server, change):
    server.press(**change)
    server.minute()
    assert server.heard()[-1] == "FAILED "
    assert not (server.fake / "dispatched.json").exists()


def test_a_power_cut_after_the_passphrase_was_taken_ends_the_request(server):
    server.press()
    server.put("die-take")
    server.now += 60
    assert server.run().returncode != 0
    server.minute()
    assert server.heard()[-1] == "FAILED "
    assert not (server.fake / "dispatched.json").exists()


def test_a_request_that_is_over_is_left_alone(server):
    server.press()
    server.put("cancelled")
    server.minute()
    assert server.heard() == ["offer 6 live -"]
    assert not (server.state / "publish" / "open").exists()


def test_github_that_is_away_or_refuses_is_told_to_the_app(server):
    server.press()
    server.minute()
    for _ in range(9):
        server.minute()
    assert server.heard()[-1].startswith("offer")
    server.minute()
    assert server.heard()[-1] == "FAILED LATE"

    server.press()
    server.put("offline")
    server.minute()
    assert server.heard()[-1] == "FAILED NO_CONTACT"


def test_a_result_the_app_did_not_hear_is_told_later(server):
    server.press()
    server.minute()
    assert server.github().returncode == 0
    server.put("tag-live-6", '{"draft": false, "published_at": "2026-12-25T12:02:00Z"}')
    server.put("app-gone")
    server.minute()
    (server.fake / "app-gone").unlink()
    server.minute()
    assert server.heard()[-2:] == ["offer - live 6", "DONE "]


def _nothing(server):
    pass


def _newer_is_installed(server):
    server.upload(8)
    server.installed(8)


# Nothing that keeps a version from being published keeps a bad one from being taken back.
@pytest.mark.parametrize(
    "state",
    [_nothing, _restarted, _sick, _paused, _person, _went_back, _by_hand, _newer_is_installed],
)
def test_a_published_version_is_taken_back_whatever_this_server_does(server, state):
    server.publish()
    state(server)
    server.press(kind="WITHDRAW")
    server.minute()
    assert (
        json.loads((server.fake / "dispatched.json").read_text())["inputs"]["action"] == "withdraw"
    )
    done = server.github()
    assert done.returncode == 0, done.stderr
    assert not (server.fake / "web" / "live-6").exists()
    (server.fake / "tag-live-6").unlink()
    server.minute()
    offered = {_nothing: "6", _newer_is_installed: "8"}.get(state, "-")
    assert server.heard()[-2:] == [f"offer {offered} live -", "DONE "]


@pytest.mark.parametrize("change", [{"sequence": 4}, {"fingerprint": "b" * 64}])
def test_only_what_is_published_is_taken_back(server, change):
    server.publish()
    (server.fake / "dispatched.json").unlink()
    server.press(kind="WITHDRAW", **change)
    server.minute()
    assert server.heard()[-1] == "FAILED "
    assert not (server.fake / "dispatched.json").exists()


def test_a_version_taken_back_is_not_published_again_with_the_old_signature(server):
    server.publish()
    old = (server.fake / "dispatched.json").read_text(encoding="utf-8")
    server.press(kind="WITHDRAW")
    server.minute()
    assert server.github().returncode == 0
    (server.fake / "tag-live-6").unlink()
    server.minute()

    server.now += 1800
    server.put("dispatched.json", old)
    done = server.github()
    assert done.returncode == 1 and "more than half an hour ago" in done.stderr
    assert not (server.fake / "web" / "live-6").exists()

    server.publish()  # a new signature does it


def test_the_changes_are_what_the_live_servers_have_not_had(server):
    entries = [
        {"version": f"r{n}", "revision": revision, "lines": [f"Muutus {n}."]}
        for n, revision in ((200, NEW), (199, "c" * 40), (198, OLD), (197, "d" * 40))
    ]
    server.documents("test-6", 6, changes=entries)
    server.live(2, revision=OLD, follows=["d" * 40])
    server.minute()
    assert server.offer()["changes"] == ["Muutus 200.", "Muutus 199."]


@pytest.mark.parametrize("wrong", ["live server", "open file", "unlocked key", "no memory"])
def test_wrong_settings_do_nothing(server, wrong):
    if wrong == "live server":
        server.settings(UPDATE_KEY_CLASS="live")
    elif wrong == "open file":
        (server.root / "token").chmod(0o644)
    elif wrong == "unlocked key":
        server.settings(UPDATE_PUBLISH_KEY_FILE=str(server.root / "release-live"))
    else:
        server.memory = "/proc"
    server.press()
    done = server.run()
    assert done.returncode == 1 and "publishing is off" in done.stderr
    assert server.heard() == []


def test_a_server_without_the_settings_does_nothing(server):
    names = ("KEY", "SEALING_KEY", "TOKEN")
    server.settings(**{f"UPDATE_PUBLISH_{name}_FILE": "" for name in names})
    server.press()
    assert server.minute() == "" and server.heard() == []


# -- GitHub's own refusals -----------------------------------------------------------------------


def _publish(server, **change) -> subprocess.CompletedProcess[str]:
    server.press()
    server.minute()
    path = server.fake / "dispatched.json"
    sent = json.loads(path.read_text(encoding="utf-8"))
    sent["inputs"].update(change)
    path.write_text(json.dumps(sent), encoding="utf-8")
    return server.github()


def test_github_publishes_nothing_without_the_test_servers_signature(server):
    paper = server.root / "forged"
    server.press()
    server.minute()
    sent = json.loads((server.fake / "dispatched.json").read_text(encoding="utf-8"))["inputs"]
    paper.write_text(sent["publication"], encoding="utf-8", newline="\n")
    sign(server.root / "release-live", "juristid-publish-live", paper)
    done = _publish(server, signature=Path(f"{paper}.sig").read_text(encoding="utf-8"))
    assert done.returncode == 1 and "no valid publication signature" in done.stderr
    assert not (server.fake / "created").exists()


def test_github_publishes_nothing_signed_in_the_future(server):
    server.press()
    server.minute()
    server.now -= 120
    done = server.github()
    assert done.returncode == 1 and "in the future" in done.stderr
    assert not (server.fake / "created").exists()


def test_github_publishes_no_older_version_over_a_newer_one(server):
    (server.fake / "web" / "live-8").mkdir()
    done = _publish(server)
    assert done.returncode == 1 and "live-8 is published already" in done.stderr


def test_the_way_back_becomes_the_test_servers_next_release(server, tmp_path):
    back = {"is_return": True, "migrations": [], "revision": OLD, "follows": [NEW]}
    image = {
        **_doc()["image"],
        "tag": f"juristid-main-web:{OLD[:12]}",
        "archive": f"juristid-main-web-{OLD[:12]}.tar.gz",
    }
    server.documents("test-6", 7, prefix="return", image=image, **back)
    older = server.fake / "web" / "test-4"
    older.mkdir()
    (older / str(image["archive"])).write_bytes(ARCHIVE)
    work = tmp_path / "back"
    work.mkdir()
    script = str(ROOT / "scripts" / "ci" / "publish_release.sh")
    done = server.run(script, "return", "6", str(work))
    assert done.returncode == 0, done.stdout + done.stderr
    made = {path.name for path in (server.fake / "web" / "test-7").iterdir()}
    papers = {"release.json", "release.json.sig", "live-release.json", "live-release.json.sig"}
    assert made == papers | {image["archive"]}


def test_the_workflow_has_no_key_and_only_a_person_or_the_server_starts_it():
    text = (ROOT / ".github" / "workflows" / "publish-release.yml").read_text(encoding="utf-8")
    read = yaml.safe_load(text)
    assert list(read[True]) == ["workflow_dispatch"] and read["permissions"] == {}
    assert "secrets." not in text and "environment:" not in text
    scripts = " ".join(str(step.get("run", "")) for step in read["jobs"]["publish"]["steps"])
    assert "${{" not in scripts  # what was typed is never part of a command
