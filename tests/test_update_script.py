"""`scripts/deploy/juristid-update.sh`, run for real against a fake Docker (docs/adr/0273).

Every row of the table «when it fails» is one test: what runs afterwards, which database is
there, and whether a person is asked for. The signature check is the real one, with keys made
for the test; the backup and its verification are stand-ins here, because they have suites of
their own. The fake keeps the running containers and the databases in small files. Synthetic
throughout; a real PostgreSQL and a real Docker are the rehearsal's.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import pytest

from tests.test_nightly_cycle_script import FAKE_FLOCK
from tests.test_release_json import (
    KEYGEN,
    OLD,
    ROOT,
    _doc,
    _image,
    _raw,
    needs_tools,
    publication,
    sign,
)

BASH = shutil.which("bash") or "bash"
NOON = 1798200000  # 25.12.2026 12:00 UTC
NEW_TAG, OLD_TAG = "a" * 12, OLD[:12]
ARCHIVE = gzip.compress(b"not really an image", mtime=0)
RUNNING = ("batch-parser", "mcp", "web", "worker")

pytestmark = needs_tools

# `running`: service|image; `dbs`: one database a line; `calls`: what was asked, one a line.
# `fail-<word>`: that step fails; `die-<word>`: the power goes there (the updater is killed).
FAKE_DOCKER = r"""#!/usr/bin/env bash
cd "$FAKE_DIR" || exit 99
say() { echo "$*" >> calls; }
gate() {
  if [ -e "die-$1" ]; then
    rm "die-$1"
    kill -9 "$(sed -nE 's/.* pid=([0-9]+).*/\1/p' "$JURISTID_HOST_LOCK/owner")"; exit 137
  fi
  [ ! -e "fail-$1" ] || exit 1
}
case "$1" in
  ps) [ "$2" != -a ] || { cat all 2>/dev/null; exit 0; }
      case "$*" in
          *com.docker.compose.service=web*) ! grep -q '^web|' running || echo web-id; exit 0 ;;
          *com.docker.compose.service=db*) echo db-id; exit 0 ;; esac
      # `late` holds N: the list is N questions behind the last `docker stop`.
      list=running; n="$(cat late 2>/dev/null || echo 0)"
      if [ -e listed ] && [ "$n" -gt 0 ]; then list=listed; echo $((n - 1)) > late; fi
      while IFS='|' read -r s i; do echo "False|$s|juristid-main-$s|$i"; done < "$list"
      [ ! -e one-off ] || echo "True|web|juristid-main-web-run-1|juristid-main-web:x"; exit 0 ;;
  rm) shift 2; [ "$1" = juristid-main-update-step ] || say "rm $*"; exit 0 ;;
  stop) shift 3; gate stop; say "stop $*"; cp running listed
    for c in "$@"; do grep -v "^${c#juristid-main-}|" running > r2; mv r2 running; done; exit 0 ;;
  exec) shift; [ "$1" != -i ] || shift; id="$1"; shift
    # The app: `request` is the one that is due, `heard` what the updater told of it.
    if [ "$id" = db-id ]; then [ -s request ] && echo 1 || echo 0; exit 0; fi
    [ ! -e app-gone ] || exit 1  # the app; the database above still answers
    shift 3; verb="$1"; shift
    case "$verb" in
      report) cat > report.json ;;
      due) [ -z "$*" ] || echo "$*" >> waited; [ -s request ] && cat request || echo NOTHING ;;
      start) rm -f request; [ ! -e cancelled ] || { echo "Too late." >&2; exit 3; }
        echo "STARTED" >> heard; gate start ;;
      result) rm -f request; [ ! -e deaf ] || exit 1; echo "$2 ${6:-}" >> heard ;;
    esac; exit 0 ;;
  load) cat > /dev/null; gate load; say load; touch loaded; exit 0 ;;
  image) [ -e loaded ] || exit 1; cat image-id; exit 0 ;;
esac
[ "$1" = compose ] || exit 97
shift
while :; do case "$1" in -p | -f | --env-file | --profile) shift 2 ;; *) break ;; esac; done
verb="$1"; shift
tag="$JURISTID_IMAGE_TAG"
if [ "$verb" = up ]; then
  shift 3; say "up $tag $*"; gate "up-$tag"
  for s in "$@"; do
    grep -v "^$s|" running > r2; mv r2 running; echo "$s|juristid-main-web:$tag" >> running
  done
  exit 0
fi
if [ "$verb" = run ]; then
  shift 5; service="$1"; shift
  case "$*" in
    *gunicorn*) word=trial ;;
    *release_checks*) word=own-checks ;;
    *recovery_fingerprint*--compare*) word=compare; cat > /dev/null ;;
    *) word="$3" ;;
  esac
  say "run $tag $service $word"
  [ "$word" != deployment_readiness ] || cat readiness 2>/dev/null || true
  [ ! -e "harm-$word" ] || rm "$JURISTID_DATA_ROOT/evidence/a letter.pdf"
  # As the evidence storage does: an object that is there is never written again.
  added="$JURISTID_DATA_ROOT/evidence/added.pdf"
  [ "$word" != data_step_apply_list ] || [ -e "$added" ] || echo new > "$added"
  gate "$word"
  case "$word" in
    showmigrations) cat plan ;;
    recovery_fingerprint) echo '{"rows": 1}' ;;
  esac
  exit 0
fi
[ "$verb" = exec ] || exit 98
shift; service="$1"; shift
if [ "$service" = web ]; then
  grep -q '^web|' running || exit 1
  case "$1" in
    cat) cat web-revision ;;
    python)
      [ ! -e "fail-serve-$tag" ] || exit 1
      # `serves-N`: it answers N times and then no more.
      if [ -s "serves-$tag" ]; then
        n="$(cat "serves-$tag")"; [ "$n" -gt 0 ] || exit 1; echo $((n - 1)) > "serves-$tag"
      fi ;;
  esac
  exit 0
fi
if [ "$1" = pg_restore ]; then
  cat > /dev/null; say "pg_restore"; gate pg_restore; echo juristid >> dbs; exit 0
fi
q="${*: -1}"
# `db-silent` holds N: the database is still repairing itself, N questions long.
if [ -s db-silent ]; then
  n="$(cat db-silent)"; [ "$n" -le 0 ] || { echo $((n - 1)) > db-silent; exit 2; }
fi
case "$q" in
  *pg_database_size*) echo 1048576 ;;
  *pg_locks*'current_database()'*) [ ! -e ai-helper ] && echo 0 || echo 1 ;;
  *pg_get_userbyid*) cat db-owner ;;
  "SELECT count(*) FROM pg_database WHERE datname = "*)
    n="${q##*= \'}"; grep -cx "${n%\'}" dbs || true ;;
  *"RENAME TO "*) gate rename; n="${q##* }"; say "rename ${n%_*}"
    grep -vx juristid dbs > d2; mv d2 dbs; echo "$n" >> dbs; gate renamed ;;
  ANALYZE) say analyze ;;
  *"datname ~ "*) grep -E '^juristid_(failed|partial)_' dbs || true ;;
  *) echo 0 ;;
esac
"""

FAKE_BACKUP = r"""#!/usr/bin/env bash
. "$(dirname "$0")/lib.sh"
host_lock_is_our_updates || exit 9
[ "${#JURISTID_UPDATE_REVISION}" = 40 ] || exit 7
echo "backup" >> "$FAKE_DIR/calls"
[ ! -e "$FAKE_DIR/fail-backup" ] || exit 1
[ ! -s "$FAKE_DIR/running" ] || ! grep -q juristid-main-web: "$FAKE_DIR/running" || exit 8
s="$FAKE_DIR/sets/20261223T000000Z"; rm -rf "$s"; mkdir -p "$s"; echo dump > "$s/database.dump"
(cd "$s" && sha256sum database.dump > SHA256SUMS)
echo "  backup set   $s"
"""
FAKE_VERIFY = (
    '#!/usr/bin/env bash\necho verify >> "$FAKE_DIR/calls"\n[ ! -e "$FAKE_DIR/fail-verify" ]\n'
)


def _write(path: Path, text: str, *, run: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    if run:
        path.chmod(0o755)


class Server:
    """One synthetic server with version OLD running, and one signed release beside it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.watch = "0"
        self.key_class = "live"
        self.now = NOON
        self.fake = root / "fake"
        self.data = root / "data"
        self.state = self.data / "update"
        self.release = root / "release"
        self.scripts = root / "host" / "scripts" / "deploy"
        shutil.copytree(ROOT / "scripts" / "deploy", self.scripts)
        _write(self.scripts / "juristid-backup.sh", FAKE_BACKUP, run=True)
        _write(self.scripts / "juristid-verify-backup.sh", FAKE_VERIFY, run=True)
        _write(root / "bin" / "docker", FAKE_DOCKER, run=True)
        _write(root / "bin" / "flock", FAKE_FLOCK, run=True)
        running = "".join(f"{name}|juristid-main-web:{OLD_TAG}\n" for name in RUNNING)
        _write(self.fake / "running", running + "db|postgres:18\ntunnel|cloudflared:1\n")
        _write(self.fake / "calls", "")
        _write(self.fake / "dbs", "postgres\njuristid\n")
        _write(self.fake / "db-owner", "juristid\n")
        _write(self.fake / "web-revision", OLD)
        _write(self.fake / "image-id", _image()["id"] + "\n")
        _write(self.data / "config" / "juristid.env", "JURISTID_INSTANCE_ROLE=live\n")
        _write(self.state / "installed", f"SEQUENCE=4\nREVISION={OLD}\n")
        _write(self.data / "evidence" / "a letter.pdf", "synthetic")
        (root / "backups").mkdir()
        _write(root / "compose.yml", "services: {}\n")
        signers = ""
        for role in ("release", "publish"):
            key = root / f"{role}-key"
            subprocess.run(  # noqa: S603
                [str(KEYGEN), "-q", "-t", "ed25519", "-N", "", "-C", "t", "-f", str(key)],
                check=True,
            )
            name = f"juristid-{role}-live"
            public = key.with_suffix(".pub").read_text(encoding="utf-8")
            signers += f'{name} namespaces="{name}" {public}'
        _write(root / "signers", signers)
        self.settings()
        self.publish()

    def settings(self, **change: str) -> None:
        values = {
            "UPDATE_KEY_CLASS": "live",
            "UPDATE_SIGNERS_FILE": str(self.root / "signers"),
            "UPDATE_COMPOSE_FILE": str(self.root / "compose.yml"),
            "UPDATE_DATA_ROOT": str(self.data),
            "UPDATE_BACKUP_ROOT": str(self.root / "backups"),
            "UPDATE_MINIMUM_FREE_GIB": "0",
            **change,
        }
        _write(self.root / "update.env", "".join(f"{k}={v}\n" for k, v in values.items()))
        (self.root / "update.env").chmod(0o600)

    def publish(self, **change: Any) -> None:
        archive = change.pop("archive", ARCHIVE)
        image = {
            **change.pop("image", _image()),
            "archive_bytes": len(archive),
            "archive_sha256": hashlib.sha256(archive).hexdigest(),
        }
        urgent = change.pop("urgent", False)
        doc = _doc(image=image, **change)
        shutil.rmtree(self.release, ignore_errors=True)
        self.release.mkdir()
        (self.release / image["archive"]).write_bytes(archive)
        papers = {"release": _raw(doc)}
        if self.key_class == "live":
            papers["publication"] = publication(_raw(doc), sequence=doc["sequence"], urgent=urgent)
        for name, raw in papers.items():
            path, role = self.release / f"{name}.json", name.replace("publication", "publish")
            path.write_bytes(raw)
            sign(self.root / f"{role}-key", f"juristid-{role}-{self.key_class}", path)
        plan = "[X]  core.0004_nightly_step_record\n"
        self.put("plan", plan + "".join(f"[ ]  {name}\n" for name in doc["migrations"]))

    def put(self, name: str, text: str = "") -> None:
        _write(self.fake / name, text)

    def run(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        chosen = arguments or ("--release-dir", str(self.release))
        return self._script("juristid-update.sh", *chosen)

    def tick(self) -> subprocess.CompletedProcess[str]:
        return self._script("juristid-update-tick.sh")

    def _script(self, name: str, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            [
                BASH,
                str(self.scripts / name),
                *("--config", str(self.root / "update.env")),
                *arguments,
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            env={
                **os.environ,
                "TZ": "UTC",
                "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
                "FAKE_DIR": str(self.fake),
                "JURISTID_HOST_LOCK": str(self.root / "host-lock"),
                "JURISTID_CYCLE_LOCK": str(self.root / "cycle-lock"),
                "JURISTID_UPDATE_START_SECONDS": "0",
                "JURISTID_UPDATE_WATCH_SECONDS": self.watch,
                "JURISTID_UPDATE_LOOK_SECONDS": "0",
                "JURISTID_UPDATE_DATABASE_SECONDS": "5",
                "JURISTID_UPDATE_STOP_SECONDS": "3",
                "JURISTID_UPDATE_NOW": str(self.now),
            },
        )

    def calls(self) -> list[str]:
        return (self.fake / "calls").read_text(encoding="utf-8").splitlines()

    def running(self) -> dict[str, str]:
        lines = (self.fake / "running").read_text(encoding="utf-8").splitlines()
        return dict(line.split("|") for line in lines)

    def databases(self) -> list[str]:
        return (self.fake / "dbs").read_text(encoding="utf-8").split()

    def result(self) -> dict[str, Any]:
        return json.loads((self.state / "status.json").read_text(encoding="utf-8"))

    def serves(self, tag: str) -> bool:
        """Exactly what ran before runs, on `tag`, and the rest was left alone."""
        ours = dict.fromkeys(RUNNING, f"juristid-main-web:{tag}")
        return self.running() == {**ours, "db": "postgres:18", "tunnel": "cloudflared:1"}


@pytest.fixture
def server(tmp_path: Path) -> Server:
    return Server(tmp_path)


def _untouched(server: Server) -> bool:
    asked = [c for c in server.calls() if c.startswith(("stop", "up", "backup", "pg_restore"))]
    return asked == [] and server.serves(OLD_TAG) and not (server.state / "journal").exists()


def test_a_good_update(server):
    done = server.run()
    assert done.returncode == 0, done.stdout + done.stderr
    assert server.serves(NEW_TAG)
    assert server.databases() == ["postgres", "juristid"]
    calls = server.calls()
    order = ["load", f"run {NEW_TAG} web showmigrations", f"run {OLD_TAG} web recovery_fingerprint"]
    order.insert(2, f"run {OLD_TAG} web deployment_readiness")
    order += ["backup", "verify", f"run {NEW_TAG} web migrate", f"run {NEW_TAG} web mcp_db_role"]
    order += [f"run {NEW_TAG} web trial", f"run {NEW_TAG} mcp check"]
    order += [f"up {NEW_TAG} {' '.join(RUNNING)}"]
    assert [c for c in calls if not c.startswith("stop")] == order
    stopped = next(i for i, c in enumerate(calls) if c.startswith("stop"))
    assert calls.index(order[2]) < stopped < calls.index(order[3])
    assert (server.state / "installed").read_text().startswith("SEQUENCE=5\nREVISION=" + "a" * 40)
    assert server.result()["result"] == "installed"
    assert not (server.state / "journal").exists()
    assert not (server.root / "host-lock").exists()
    assert not list(server.state.glob("work.*"))
    # The same release again is not above what is installed.
    server.put("web-revision", "a" * 40)
    assert server.run().returncode == 1


def test_a_list_that_is_a_moment_behind_does_not_end_the_update(server):
    server.put("late", "2")
    done = server.run()
    assert done.returncode == 0, done.stderr
    assert server.running()["web"] == f"juristid-main-web:{NEW_TAG}"


def test_a_service_that_does_not_end_is_named_and_the_update_goes_back(server):
    server.put("late", "9")
    done = server.run()
    assert done.returncode == 4
    assert "juristid-main-web" in (done.stdout + done.stderr).split("still running:")[1]
    assert server.running()["web"] == f"juristid-main-web:{OLD_TAG}"
    assert not any(call.startswith("run") and "migrate" in call for call in server.calls())


def test_a_check_changes_nothing(server):
    done = server.run("--release-dir", str(server.release), "--check")
    assert done.returncode == 0 and "MAY BE INSTALLED r200" in done.stdout
    assert _untouched(server)


def test_an_image_that_is_there_already_is_not_loaded_again(server):
    server.put("plan", "[ ]  core.0006_x\n")
    assert server.run().returncode == 1
    assert server.run().returncode == 1
    assert server.calls().count("load") == 1


def test_data_steps_and_the_search_index_run_before_the_trial(server):
    server.publish(data_steps=[["data_step_apply_list", "--file=x.json"]], search_rebuild=True)
    assert server.run().returncode == 0
    words = [c.split()[-1] for c in server.calls() if c.startswith("run ")]
    steps = ["data_step_apply_list", "rebuild_search_index"]
    assert words[3:] == ["migrate", "mcp_db_role", *steps, "trial", "check"]


def test_split_database_roles_migrate_through_the_migrator(server):
    server.put("db-owner", "juristid_owner\n")
    assert server.run().returncode == 1  # the migrator's file is missing: no path is safe
    assert _untouched(server)
    _write(
        server.data / "config" / "juristid-migrate.env",
        "POSTGRES_USER=juristid_migrator\nPOSTGRES_ASSUME_ROLE=juristid_owner\n"
        "POSTGRES_PASSWORD=x\n",
    )
    assert server.run().returncode == 0
    assert f"run {NEW_TAG} migrate migrate" in server.calls()
    assert f"run {NEW_TAG} migrate database_roles" in server.calls()
    # The application's account may not set a role any more; the start-up check still asks.
    assert f"run {NEW_TAG} web mcp_db_role" not in server.calls()
    assert f"run {NEW_TAG} mcp check" in server.calls()


# -- refused or waiting: the site is not touched --------------------


@pytest.mark.parametrize(
    ("break_it", "code", "reason"),
    [
        (
            lambda s: s.put("plan", "[ ]  core.0005_instance_mark\n[ ]  core.0006_x\n"),
            1,
            "signed ones",
        ),
        (lambda s: s.put("plan", "[X]  core.0004_x\n"), 1, "signed ones"),
        (lambda s: s.put("image-id", "sha256:" + "e" * 64), 1, "the loaded image is"),
        (lambda s: s.put("image-id", ""), 1, "has no id"),
        (lambda s: s.put("web-revision", "c" * 40), 1, "the records say"),
        (lambda s: s.put("one-off"), 3, "one-off container"),
        (lambda s: s.put("ai-helper"), 3, "an AI helper is running"),
        (lambda s: s.settings(UPDATE_KEY_CLASS="test"), 1, "do not say the same"),
        (lambda s: s.settings(UPDATE_MINIMUM_FREE_GIB="99999"), 1, "free space"),
        (lambda s: s.settings(UPDATE_SIGNERS_FILE=""), 1, "not complete"),
        (lambda s: (s.state / "PAUSED").touch(), 3, "paused"),
        (lambda s: s.publish(host_version=99), 3, "host files"),
        (
            lambda s: _write(s.root / "host-lock" / "owner", "owner=backup pid=1 x\n"),
            3,
            "host lock",
        ),
        (
            lambda s: (s.release / _image()["archive"]).write_bytes(ARCHIVE + b"x"),
            1,
            "another size",
        ),
        (lambda s: (s.release / "release.json").write_bytes(_raw(_doc())), 1, "no valid live"),
        (lambda s: (s.release / "release.json.sig").unlink(), 1, "not in the release folder"),
        (lambda s: (s.release / "publication.json").unlink(), 1, "not in the release folder"),
        (lambda s: (s.state / "installed").unlink(), 1, "not finished"),
        (
            lambda s: _write(s.data / "config" / "juristid.env", "JURISTID_INSTANCE_ROLE=lve\n"),
            1,
            "do not say the same",
        ),
        (
            lambda s: s.put("running", "db|postgres:18\nmcp|juristid-main-web:x\n"),
            1,
            "web is not running",
        ),
        (
            lambda s: s.put("running", "web|juristid-main-web:x\nmcp|juristid-main-web:y\n"),
            1,
            "different versions",
        ),
    ],
)
def test_what_is_not_right_leaves_the_site_alone(server, break_it, code, reason):
    break_it(server)
    before = server.running()
    done = server.run()
    assert done.returncode == code, done.stdout + done.stderr
    assert reason in done.stdout + done.stderr
    assert server.running() == before
    assert not [c for c in server.calls() if c.startswith(("stop", "up", "backup"))]
    assert not (server.state / "journal").exists()
    assert not list(server.state.glob("work.*"))


def test_a_running_version_that_is_unwell_is_named_and_the_site_stays_open(server):
    server.put("readiness", "This deployment is not ready:\n  - 16 organisations are missing.\n")
    server.put("fail-deployment_readiness")
    done = server.run()
    assert done.returncode == 1
    assert "not ready itself: 16 organisations are missing." in done.stdout
    assert _untouched(server)


@pytest.mark.parametrize("step", ["mcp_db_role", "trial", "check"])
def test_a_connection_or_a_page_that_would_not_work_goes_back_before_the_site_opens(server, step):
    server.put(f"fail-{step}")
    done = server.run()
    assert done.returncode == 4, done.stdout + done.stderr
    assert server.serves(OLD_TAG)
    assert not any(call.startswith(f"up {NEW_TAG}") for call in server.calls())


def test_both_connections_get_the_new_versions_list(server):
    running = (server.fake / "running").read_text()
    server.put("running", f"{running}mcp-writer|juristid-main-web:{OLD_TAG}\n")
    done = server.run()
    assert done.returncode == 0, done.stdout + done.stderr
    calls = server.calls()
    for call in ("web mcp_db_role", "web mcp_writer_db_role", "mcp check", "mcp-writer check"):
        assert f"run {NEW_TAG} {call}" in calls


def test_a_page_that_does_not_open_closes_nothing_when_the_database_stays_as_it_is(server):
    server.publish(migrations=[])
    server.put("fail-own-checks")
    done = server.run()
    assert done.returncode == 1 and "a page does not open" in done.stdout + done.stderr
    assert _untouched(server)
    (server.fake / "fail-own-checks").unlink()
    done = server.run("--release-dir", str(server.release), "--check")
    assert done.returncode == 0 and _untouched(server)
    assert server.calls().count(f"run {NEW_TAG} web own-checks") == 2


def test_a_return_is_not_held_back_by_a_page(server):
    server.publish(migrations=[], is_return=True)
    server.put("fail-own-checks")
    assert server.run().returncode == 0


def test_the_trial_runs_the_checks_the_release_brought(server):
    assert "python manage.py release_checks" in (server.scripts / "juristid-update.sh").read_text()
    assert (ROOT / "app/core/management/commands/release_checks.py").is_file()


# -- one signature: a live server with no test server before it (docs/adr/0287) --------------------


def test_one_signature_is_enough_only_where_the_server_says_so(server):
    (server.release / "publication.json").unlink()
    (server.release / "publication.json.sig").unlink()
    assert server.run().returncode == 1
    assert _untouched(server)
    server.settings(UPDATE_SIGNATURES="1")
    done = server.run()
    assert done.returncode == 0, done.stdout + done.stderr
    assert server.serves(NEW_TAG)


@pytest.mark.parametrize(
    "change",
    [{"UPDATE_SIGNATURES": "0"}, {"UPDATE_SIGNATURES": "1", "UPDATE_KEY_CLASS": "test"}],
)
def test_no_other_number_of_signatures_is_taken(server, change):
    server.settings(**change)
    done = server.run()
    assert done.returncode == 1 and "UPDATE_SIGNATURES" in done.stdout + done.stderr
    assert _untouched(server)


def test_with_one_signature_that_signature_is_still_wanted(server):
    server.settings(UPDATE_SIGNATURES="1")
    release = server.release / "release.json"
    release.write_bytes(release.read_bytes().replace(b'"r200"', b'"r201"'))
    assert server.run().returncode == 1
    assert _untouched(server)


def test_with_one_signature_an_unwell_version_can_be_repaired(server):
    """Nobody can mark a release urgent there, so the trial start decides."""
    server.settings(UPDATE_SIGNATURES="1")
    server.put("readiness", "This deployment is not ready:\n  - 16 organisations are missing.\n")
    server.put("fail-deployment_readiness")
    done = server.run()
    assert done.returncode == 0, done.stdout + done.stderr
    assert "WARNING: the running version is not ready itself: 16 organ" in done.stdout + done.stderr
    assert server.serves(NEW_TAG)


def test_an_urgent_release_may_be_the_repair(server):
    server.publish(urgent=True)
    server.put("fail-deployment_readiness")
    assert server.run().returncode == 0
    assert server.serves(NEW_TAG)


def test_a_link_in_the_release_folder_is_not_followed(server):
    real = server.root / "elsewhere"
    (server.release / "release.json").rename(real)
    (server.release / "release.json").symlink_to(real)
    assert server.run().returncode == 1
    assert _untouched(server)


# -- going back --------------------


@pytest.mark.parametrize("step", ["stop", "recovery_fingerprint", "backup", "verify"])
def test_before_any_change_the_old_version_starts_again(server, step):
    server.put(f"fail-{step}")
    done = server.run()
    assert done.returncode == 4, done.stdout + done.stderr
    assert server.serves(OLD_TAG)
    assert server.databases() == ["postgres", "juristid"]
    assert "pg_restore" not in server.calls()
    assert server.result()["result"] == "went-back"


@pytest.mark.parametrize(
    "step", ["migrate", "data_step_apply_list", "rebuild_search_index", "trial"]
)
def test_before_opening_the_database_is_put_back_and_the_changed_one_kept(server, step):
    server.publish(data_steps=[["data_step_apply_list"]], search_rebuild=True)
    server.put(f"fail-{step}")
    done = server.run()
    assert done.returncode == 4, done.stdout + done.stderr
    assert server.serves(OLD_TAG)
    kept = [name for name in server.databases() if name.startswith("juristid_failed_5_")]
    assert len(kept) == 1 and "juristid" in server.databases()
    assert server.result()["kept_databases"] == kept
    calls = server.calls()
    assert calls.index("pg_restore") < calls.index("analyze")
    assert calls.index("analyze") < calls.index(f"run {OLD_TAG} web compare")
    # Not tried again by itself, only when somebody says so.
    again = server.run()
    assert again.returncode == 1 and "did not work here before" in again.stdout
    (server.fake / f"fail-{step}").unlink()
    assert server.run("--release-dir", str(server.release), "--again").returncode == 0
    assert server.serves(NEW_TAG)


@pytest.mark.parametrize("also_fails", [False, True])
def test_a_data_step_that_deletes_a_stored_file_stops_with_the_site_closed(server, also_fails):
    server.publish(data_steps=[["data_step_apply_list"]])
    server.put("harm-data_step_apply_list")
    if also_fails:
        server.put("fail-data_step_apply_list")
    done = server.run()
    assert done.returncode == 5, done.stdout + done.stderr
    assert "stored files" in server.result()["step"]
    assert "web" not in server.running()
    assert "pg_restore" not in server.calls()


def test_a_release_that_changes_no_data_goes_back_without_a_restore(server):
    server.publish(migrations=[])
    server.put("fail-trial")
    assert server.run().returncode == 4
    assert server.serves(OLD_TAG)
    assert "pg_restore" not in server.calls()


@pytest.mark.parametrize("step", ["pg_restore", "compare"])
def test_a_way_back_that_fails_leaves_the_site_closed_and_asks_for_a_person(server, step):
    server.put("fail-migrate")
    server.put(f"fail-{step}")
    done = server.run()
    assert done.returncode == 5, done.stdout + done.stderr
    assert "web" not in server.running()
    assert server.result()["result"] == "needs-a-person"
    assert server.run().returncode == 5  # and nothing more happens by itself
    # A person has removed the cause: the way back is finished, the half restored one kept.
    (server.fake / f"fail-{step}").unlink()
    (server.state / "NEEDS-A-PERSON").unlink()
    assert server.run("--resume").returncode == 4
    assert server.serves(OLD_TAG)
    assert "juristid" in server.databases()


def test_after_opening_the_old_version_takes_over_the_same_database(server):
    server.put(f"fail-serve-{NEW_TAG}")
    done = server.run()
    assert done.returncode == 4, done.stdout + done.stderr
    assert server.serves(OLD_TAG)
    assert "pg_restore" not in server.calls()
    assert server.databases() == ["postgres", "juristid"]


REPAIR = ["core.0005_instance_mark", "core.0006_repair"]


def _publish_repair(server: Server, sequence: int) -> None:
    """The next ordinary release. The database has 0005, and what runs calls itself older."""
    server.publish(sequence=sequence, migrations=REPAIR)
    server.put("plan", "[X]  core.0005_instance_mark\n[ ]  core.0006_repair\n")
    server.put("fail-deployment_readiness")


@pytest.mark.parametrize("power_cut", [False, True])
def test_after_a_way_back_the_repairing_release_installs(server, power_cut):
    server.put(f"fail-serve-{NEW_TAG}")
    if power_cut:
        server.put(f"die-up-{OLD_TAG}")
        server.run()
        assert "PHASE=stepping-back" in (server.state / "journal").read_text(encoding="utf-8")
        assert server.run("--resume").returncode == 4
    else:
        assert server.run().returncode == 4
    (server.fake / f"fail-serve-{NEW_TAG}").unlink()
    _publish_repair(server, 6)
    done = server.run()
    assert done.returncode == 0, done.stdout + done.stderr
    assert "applied here already: core.0005_instance_mark" in done.stdout
    assert server.serves(NEW_TAG)


def test_after_a_return_release_the_next_ordinary_one_installs(server):
    assert server.run().returncode == 0
    server.put("web-revision", _doc()["revision"])
    back = _image(tag=f"juristid-main-web:{OLD_TAG}", archive=f"juristid-main-web-{OLD_TAG}.tar.gz")
    change = {"is_return": True, "migrations": [], "image": back}
    server.publish(revision=OLD, follows=[_doc()["revision"]], sequence=6, **change)
    done = server.run()
    assert done.returncode == 0, done.stdout + done.stderr
    assert server.serves(OLD_TAG)
    server.put("web-revision", OLD)
    _publish_repair(server, 7)
    done = server.run()
    assert done.returncode == 0, done.stdout + done.stderr
    assert server.serves(NEW_TAG)


def test_after_a_way_back_other_migrations_are_still_refused(server):
    server.put(f"fail-serve-{NEW_TAG}")
    assert server.run().returncode == 4
    _publish_repair(server, 6)
    server.put("plan", "[X]  core.0005_instance_mark\n[ ]  core.0007_x\n")
    done = server.run()
    assert done.returncode == 1
    assert "signed ones" in done.stdout
    assert server.serves(OLD_TAG)


def test_a_version_that_stops_answering_in_its_first_half_hour_steps_back(server):
    server.watch = "60"
    server.put(f"serves-{NEW_TAG}", "4")
    done = server.run()
    assert done.returncode == 4, done.stdout + done.stderr
    assert server.serves(OLD_TAG)
    assert "stopped answering" in server.result()["step"]
    assert "pg_restore" not in server.calls()


def test_after_opening_the_old_version_gets_its_own_search_index(server):
    server.publish(search_rebuild=True)
    server.put(f"fail-serve-{NEW_TAG}")
    assert server.run().returncode == 4
    calls = server.calls()
    rebuilt = calls.index(f"run {OLD_TAG} web rebuild_search_index")
    assert rebuilt > calls.index(f"up {OLD_TAG} {' '.join(RUNNING)}")


def test_a_power_cut_while_stepping_back_does_not_try_the_new_version_again(server):
    server.put(f"fail-serve-{NEW_TAG}")
    server.put(f"die-up-{OLD_TAG}")
    server.run()
    (server.fake / f"fail-serve-{NEW_TAG}").unlink()
    assert server.run("--resume").returncode == 4
    assert server.serves(OLD_TAG)


@pytest.mark.parametrize(
    "change",
    [
        {"previous_works_on_schema": False},
        {"data_steps": [["data_step_apply_list"]]},
    ],
)
def test_after_opening_an_unproven_release_never_goes_back_by_itself(server, change):
    server.publish(**change)
    server.put(f"fail-serve-{NEW_TAG}")
    assert server.run().returncode == 5
    assert "pg_restore" not in server.calls()
    assert not any(call.startswith(f"up {OLD_TAG}") for call in server.calls())


# -- a Docker that names images by their manifest --------------------


def _archive(config: str) -> tuple[bytes, str]:
    """What `docker save` writes, as far as names go; and the manifest's digest."""
    manifest = json.dumps({"config": {"digest": config}}).encode()
    digest = hashlib.sha256(manifest).hexdigest()
    index = json.dumps({"manifests": [{"digest": f"sha256:{digest}"}]}).encode()
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as tar:
        for name, data in {"index.json": index, f"blobs/sha256/{digest}": manifest}.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    return packed.getvalue(), f"sha256:{digest}"


def test_a_new_docker_names_the_signed_image_by_its_manifest(server):
    archive, name = _archive(_image()["id"])
    server.publish(archive=archive)
    server.put("image-id", name)
    done = server.run()
    assert done.returncode == 0, done.stdout + done.stderr
    assert server.serves(NEW_TAG)


def test_a_manifest_that_names_another_image_is_refused(server):
    archive, name = _archive("sha256:" + "e" * 64)
    server.publish(archive=archive)
    server.put("image-id", name)
    done = server.run()
    assert done.returncode == 1
    assert "the loaded image is" in done.stdout + done.stderr
    assert server.serves(OLD_TAG)


# -- the power goes --------------------


@pytest.mark.parametrize(
    ("step", "restored"),
    [("recovery_fingerprint", False), ("migrate", True), ("trial", True)],
)
def test_an_interrupted_update_is_put_back_first(server, step, restored):
    server.put(f"die-{step}")
    assert server.run().returncode not in (0, 4, 5)
    assert "web" not in server.running()
    done = server.run("--resume")
    assert done.returncode == 4, done.stdout + done.stderr
    assert server.serves(OLD_TAG)
    assert ("pg_restore" in server.calls()) is restored
    assert server.run("--resume").returncode == 0


def test_a_container_left_under_a_temporary_name_is_removed_before_the_start(server):
    """The power went while Compose replaced it (seen in the rehearsal)."""
    ours = f"juristid-main-web:{OLD_TAG}"
    server.put(
        "all",
        f"65b8eb51af85_juristid-main-web|{ours}\njuristid-main-mcp|{ours}\n"
        "65b8eb51af86_juristid-main-db|postgres:18\n",
    )
    assert server.run().returncode == 0
    calls = server.calls()
    assert "rm 65b8eb51af85_juristid-main-web" in calls
    assert len([call for call in calls if call.startswith("rm ")]) == 1
    assert calls.index("rm 65b8eb51af85_juristid-main-web") < calls.index(
        next(call for call in calls if call.startswith("up "))
    )


def test_after_a_power_cut_the_database_gets_time_to_repair_itself(server):
    server.put("fail-migrate")
    server.put("die-pg_restore")
    server.run()
    server.put("db-silent", "1")
    done = server.run("--resume")
    assert done.returncode == 4, done.stdout + done.stderr
    assert server.serves(OLD_TAG)


def test_a_database_that_stays_silent_is_waited_for_and_nobody_gives_up(server):
    server.put("die-migrate")
    server.run()
    server.put("db-silent", "99")
    assert server.run("--resume").returncode == 3
    assert (server.state / "journal").exists()
    assert not (server.state / "NEEDS-A-PERSON").exists()
    server.put("db-silent", "0")
    assert server.run("--resume").returncode == 4
    assert server.serves(OLD_TAG)


@pytest.mark.parametrize("step", ["renamed", "pg_restore"])
def test_an_interrupted_way_back_is_finished(server, step):
    server.put("fail-migrate")
    server.put(f"die-{step}")
    server.run()
    assert "web" not in server.running()
    done = server.run("--resume")
    assert done.returncode == 4, done.stdout + done.stderr
    assert server.serves(OLD_TAG)
    names = server.databases()
    assert names.count("juristid") == 1
    assert len([n for n in names if n.startswith("juristid_failed_")]) == 1


def test_a_power_cut_while_opening_finishes_the_opening(server):
    server.put(f"die-up-{NEW_TAG}")
    server.run()
    assert server.run("--resume").returncode == 0
    assert server.serves(NEW_TAG)
    assert "pg_restore" not in server.calls()
    assert (server.state / "installed").read_text().startswith("SEQUENCE=5\n")


# -- the backup under the update's own lock --------------------


@pytest.mark.parametrize(
    ("owner", "claimed", "ours"),
    [
        ("update pid=$$", "1", True),
        ("update pid=$$", "0", False),
        ("update pid=1", "1", False),
        ("d1 pid=$$", "1", False),
    ],
)
def test_only_the_updates_own_child_runs_under_its_lock(tmp_path, owner, claimed, ours):
    lib = (ROOT / "scripts" / "deploy" / "lib.sh").as_posix()
    script = (
        f'mkdir "$JURISTID_HOST_LOCK"; echo "owner={owner} now" > "$JURISTID_HOST_LOCK/owner"\n'
        f"JURISTID_HOST_LOCK_FROM_UPDATE={claimed} bash -c '. \"{lib}\"; host_lock_is_our_updates'"
        "; exit $?"
    )
    done = subprocess.run(  # noqa: S603
        [BASH, "-c", script],
        env={**os.environ, "JURISTID_HOST_LOCK": (tmp_path / "lock").as_posix()},
        timeout=60,
        check=False,
    )
    assert (done.returncode == 0) is ours
