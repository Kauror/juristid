"""`scripts/deploy/juristid-update-tick.sh` against a fake GitHub and a fake app (docs/adr/0275).

The fake `curl` serves files from a folder. Everything behind it is real or is the fake of
`tests/test_update_script.py`: the signatures, the updater and its way back.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from tests.test_release_json import NEW, OLD, _image, needs_tools
from tests.test_update_script import NEW_TAG, OLD_TAG, Server, _write

pytestmark = needs_tools

FAKE_CURL = r"""#!/usr/bin/env bash
out="" url="${*: -1}"
while [ "$#" -gt 1 ]; do case "$1" in --output) out="$2"; shift 2 ;; *) shift ;; esac; done
echo "$url" >> "$FAKE_DIR/asked"
[ ! -e "$FAKE_DIR/offline" ] || exit 6
case "$url" in
  https://api.github.com/repos/koda/juristid/releases*) cp "$FAKE_DIR/list.json" "$out" ;;
  https://github.com/koda/juristid/releases/download/*)
    cp "$FAKE_DIR/web/${url#*/download/}" "$out" ;;
  *) exit 22 ;;
esac
"""
FAKE_NOTIFY = '#!/usr/bin/env bash\necho "$4 | $6 | $8" >> "$FAKE_DIR/told"\n'


ID = "01940000-0000-7000-8000-000000000001"


class Site(Server):
    """The same server, with its releases on a fake GitHub instead of in a folder."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        _write(root / "bin" / "curl", FAKE_CURL, run=True)
        _write(root / "bin" / "notify", FAKE_NOTIFY, run=True)
        self.tags: list[str] = []
        self.settings()

    def settings(self, **change: str) -> None:
        super().settings(
            **{
                "UPDATE_REPOSITORY": "koda/juristid",
                "UPDATE_NIGHT_FROM": "01:00",
                "UPDATE_NIGHT_UNTIL": "04:00",
                "UPDATE_NOTIFY": str(self.root / "bin" / "notify"),
                **change,
            }
        )

    def upload(self, sequence: int = 5, tag: str = "", **change) -> None:
        self.publish(sequence=sequence, **change)
        tag = tag or f"live-{sequence}"
        shutil.copytree(self.release, self.fake / "web" / tag)
        self.tags.append(tag)
        listed = [{"tag_name": name, "draft": False} for name in self.tags]
        self.put("list.json", json.dumps(listed))

    def report(self) -> dict[str, Any]:
        """What the app was last told."""
        return json.loads((self.fake / "report.json").read_text(encoding="utf-8"))

    def press(self, sequence: int = 5, fingerprint: str = "") -> None:
        """An administrator asked for it, and the time has come."""
        path = self.fake / "web" / f"{self.key_class}-{sequence}" / "release.json"
        fingerprint = fingerprint or hashlib.sha256(path.read_bytes()).hexdigest()
        self.put("request", f"{ID} {sequence} {fingerprint}\n")

    def heard(self) -> list[str]:
        """What the app heard of the request."""
        path = self.fake / "heard"
        return path.read_text(encoding="utf-8").split("\n")[:-1] if path.exists() else []

    def told(self) -> list[str]:
        path = self.fake / "told"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def asked(self) -> list[str]:
        return (self.fake / "asked").read_text(encoding="utf-8").splitlines()


@pytest.fixture
def site(tmp_path: Path) -> Site:
    return Site(tmp_path)


def test_without_a_settings_file_nothing_happens(site):
    (site.root / "update.env").unlink()
    done = site.tick()
    assert done.returncode == 0 and "updates are off" in done.stdout
    assert not (site.fake / "asked").exists()


def test_settings_that_are_not_complete_install_nothing(site):
    site.settings(UPDATE_NIGHT_FROM="")
    assert site.tick().returncode == 1
    assert not (site.fake / "asked").exists()


def test_a_release_is_offered_and_installed_only_after_the_press(site):
    site.upload()
    for _ in range(3):
        done = site.tick()
        assert done.returncode == 0, done.stdout + done.stderr
        site.now += 900
    assert site.serves(OLD_TAG)
    release = (site.fake / "web" / "live-5" / "release.json").read_bytes()
    report = site.report()
    assert report["offer"] == {
        "sequence": 5,
        "fingerprint": hashlib.sha256(release).hexdigest(),
        "version": "r200",
        "published_at": "2026-12-24T09:32:00Z",
        "urgent": False,
        "is_return": False,
        "night_allowed": True,
        "needs_host_files": False,
        "changes": ["Otsing leiab ka lühendi järgi."],
    }
    assert report["running"] == {"version": "", "installed_at": None}
    assert report["contact_at"] == "2026-12-25T12:30:00Z"
    assert (report["night_from"], report["night_until"]) == ("01:00", "04:00")
    # Told once, and fetched once: after that only the list.
    installable = "r200 can be installed: an administrator starts it in the app"
    assert site.told() == [f"INFO offered-5 | {installable} | normal"]
    assert len(site.asked()) == 3 + 5

    site.press()
    done = site.tick()
    assert done.returncode == 0, done.stdout + done.stderr
    assert site.serves(NEW_TAG)
    assert site.heard() == ["STARTED", "WATCHING ", "INSTALLED "]
    assert site.told()[1:] == ["INFO installed-5 | r200 is installed | normal"]
    assert not (site.state / "downloads").exists()
    assert not (site.state / "request").exists() and not (site.state / "answer").exists()
    # And then there is nothing more to offer.
    assert "nothing to install" in site.tick().stdout
    report = site.report()
    assert report["offer"] is None and report["running"]["version"] == "r200"
    assert report["running"]["installed_at"]


def test_the_app_reads_what_the_timer_reports(site):
    """The real reader of the app, on a real report."""
    from app.version_update.reports import _read

    site.upload(data_steps=[["data_step_apply_list"]], urgent=True)
    site.tick()
    found = _read(site.report(), dt.datetime.now(dt.UTC))
    assert found.offer and found.offer.urgent and not found.offer.night_allowed


def test_github_is_asked_every_quarter_of_an_hour_and_the_app_told_when_something_changed(site):
    site.tick()
    first = len(site.asked())
    (site.fake / "report.json").unlink()
    for _ in range(14):
        site.now += 60
        assert site.tick().returncode == 0
    assert len(site.asked()) == first and not (site.fake / "report.json").exists()
    site.now += 60
    site.tick()
    assert len(site.asked()) == first + 1 and site.report()["offer"] is None


def test_an_app_that_does_not_answer_is_told_later(site):
    site.upload()
    site.put("app-gone")
    done = site.tick()
    assert done.returncode == 0 and "did not take the report" in done.stdout
    (site.fake / "app-gone").unlink()
    site.now += 60
    site.tick()
    assert site.report()["offer"]["sequence"] == 5


@pytest.mark.parametrize(
    ("change", "allowed"),
    [
        ({}, True),
        ({"migrations": [], "previous_works_on_schema": False}, True),
        ({"previous_works_on_schema": False}, False),
        ({"data_steps": [["data_step_apply_list"]]}, False),
    ],
)
def test_the_night_is_only_for_what_can_go_back_by_itself(site, change, allowed):
    site.upload(**change)
    site.tick()
    assert site.report()["offer"]["night_allowed"] is allowed


def test_a_server_that_skipped_versions_reads_all_their_changes(site):
    entries = [
        {"version": f"r{n}", "revision": revision, "lines": [f"Muutus {n}."]}
        for n, revision in ((202, NEW), (201, "c" * 40), (200, OLD), (199, "d" * 40))
    ]
    site.upload(changes=entries)
    site.tick()
    assert site.report()["offer"]["changes"] == ["Muutus 202.", "Muutus 201."]


# -- the request -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sequence", "fingerprint"), [(5, "b" * 64), (4, "b" * 64), (999, "b" * 64)]
)
def test_only_the_release_that_was_offered_is_installed(site, sequence, fingerprint):
    site.upload()
    site.press(sequence, fingerprint)
    assert site.tick().returncode == 0
    assert site.serves(OLD_TAG)
    assert site.heard() == ["NOT_STARTED WITHDRAWN"]


def test_an_answer_of_the_app_in_another_form_does_nothing(site):
    site.upload()
    site.put("request", f"{ID} 5 {'b' * 64} juristid-main-web:x\n")
    assert "cannot be read" in site.tick().stdout
    assert site.serves(OLD_TAG) and site.heard() == []


def test_a_release_withdrawn_after_the_press_does_not_start(site):
    site.upload()
    site.tick()
    site.press()
    site.put("list.json", "[]")
    site.now += 60
    site.tick()
    assert site.serves(OLD_TAG) and site.heard() == ["NOT_STARTED WITHDRAWN"]
    assert site.report()["offer"] is None


def test_a_newer_release_does_not_change_what_was_asked_for(site):
    site.upload(5)
    site.press(5)
    site.upload(6, revision="c" * 40, image=_image_of("c" * 40))
    done = site.tick()
    assert done.returncode == 0, done.stdout + done.stderr
    assert "sequence=5 result=installed" in (site.state / "history.log").read_text("utf-8")


def test_a_cancelled_request_does_not_start(site):
    site.upload()
    site.press()
    site.put("cancelled")
    assert "was cancelled" in site.tick().stdout
    assert site.serves(OLD_TAG) and site.heard() == []
    assert not (site.state / "request").exists()


def test_a_request_behind_a_lock_does_not_ask_github_every_minute(site):
    """Without a login GitHub allows an address 60 calls an hour, all its traffic together."""
    site.upload()
    site.tick()
    site.press()
    lock = site.root / "host-lock"
    _write(lock / "owner", "owner=backup pid=1 now\n")
    before = len(site.asked())
    for _ in range(14):
        site.now += 60
        assert site.tick().returncode == 0
    assert len(site.asked()) == before
    waited = (site.fake / "waited").read_text("utf-8").split("\n")[:-1]
    assert waited == ["--waiting BUSY"] * 14
    for _ in range(16):  # and the usual look goes on: once a quarter of an hour
        site.now += 60
        site.tick()
    assert len(site.asked()) == before + 2
    assert site.serves(OLD_TAG) and site.heard() == []
    shutil.rmtree(lock)
    site.now += 60
    assert site.tick().returncode == 0
    assert site.serves(NEW_TAG)


def test_a_silent_github_is_asked_again_after_a_few_minutes(site):
    site.upload()
    site.tick()
    site.press()
    site.put("offline")
    before = len(site.asked())
    for _ in range(10):
        site.now += 60
        assert site.tick().returncode == 0
    assert len(site.asked()) == before + 2
    waited = (site.fake / "waited").read_text("utf-8").split("\n")[:-1]
    assert waited == ["--waiting NO_CONTACT"] * 9
    assert site.serves(OLD_TAG) and site.heard() == []
    (site.fake / "offline").unlink()
    site.now += 60
    assert site.tick().returncode == 0
    assert site.serves(NEW_TAG)


def test_a_request_the_app_does_not_answer_about_costs_no_call(site):
    site.upload()
    site.tick()
    site.press()
    site.put("app-gone")
    before = len(site.asked())
    for _ in range(5):
        site.now += 60
        site.tick()
    assert len(site.asked()) == before and site.serves(OLD_TAG)


def test_a_request_during_a_pause_does_not_start(site):
    site.upload()
    site.tick()
    site.press()
    (site.state / "PAUSED").touch()
    site.now += 60
    assert site.tick().returncode == 0
    assert site.serves(OLD_TAG) and site.heard() == []
    assert site.report()["offer"] is None


def test_a_refusal_for_lack_of_space_is_told_to_the_app(site):
    site.upload()
    site.tick()
    site.press()
    site.settings(UPDATE_MINIMUM_FREE_GIB="99999")
    site.now += 60
    assert site.tick().returncode == 1
    assert site.serves(OLD_TAG) and site.heard() == ["STARTED", "NOT_STARTED SPACE"]


def test_power_that_goes_between_the_press_and_the_first_change(site):
    """Taken, and nothing was done: the next run says so, and it can be asked for again."""
    site.upload()
    site.press()
    site.put("fail-start")
    site.tick()
    assert site.heard() == ["STARTED"]
    site.now += 60
    site.tick()
    assert site.heard() == ["STARTED", "NOT_STARTED "] and site.serves(OLD_TAG)


def test_a_result_is_repeated_until_the_app_has_it(site):
    site.upload()
    site.press()
    site.put("deaf")
    assert site.tick().returncode == 0
    assert site.serves(NEW_TAG) and site.heard() == ["STARTED"]
    (site.fake / "deaf").unlink()
    site.now += 60
    site.tick()
    assert site.heard() == ["STARTED", "INSTALLED "]
    site.now += 60
    site.tick()
    assert len(site.heard()) == 2


# -- which release -----------------------------------------------------------------------


def test_the_newest_release_that_follows_the_running_version_is_offered(site):
    site.upload(5)
    site.upload(6, follows=[NEW], revision="c" * 40, image=_image_of("c" * 40))
    assert site.tick().returncode == 0
    assert site.report()["offer"]["sequence"] == 5


def test_a_return_is_offered_like_any_other_and_names_no_changes(site):
    site.upload(is_return=True, migrations=[])
    site.tick()
    offer = site.report()["offer"]
    assert offer["is_return"] and offer["changes"] == []


def _image_of(revision: str) -> dict:
    short = revision[:12]
    return {
        **_image(tag=f"juristid-main-web:{short}", archive=f"juristid-main-web-{short}.tar.gz"),
    }


def test_a_published_return_calls_off_the_update_that_has_not_run(site):
    site.upload(5)
    back = {"is_return": True, "migrations": [], "follows": [NEW]}
    site.upload(6, revision=OLD, image=_image_of(OLD), **back)
    done = site.tick()
    assert done.returncode == 0 and "called off" in done.stdout, done.stdout + done.stderr
    assert site.report()["offer"] is None


def test_releases_for_another_class_are_not_even_fetched(site):
    site.upload(5, tag="test-5")
    assert "nothing to install" in site.tick().stdout
    assert len(site.asked()) == 1


def test_a_release_under_another_number_is_passed_over(site):
    site.upload(5, tag="live-9")
    assert site.tick().returncode == 0
    assert site.report()["offer"] is None


def test_a_release_that_nobody_published_waits_quietly(site):
    site.upload()
    for name in ("publication.json", "publication.json.sig"):
        (site.fake / "web" / "live-5" / name).unlink()
    done = site.tick()
    assert done.returncode == 0 and "is not complete yet" in done.stdout + done.stderr
    assert site.report()["offer"] is None and site.told() == []


@pytest.mark.parametrize("name", ["release.json", "publication.json"])
def test_a_false_signature_is_told_once_a_day_and_never_installed(site, name):
    site.upload()
    path = site.fake / "web" / "live-5" / name
    path.write_bytes(path.read_bytes().replace(b"live", b"lite"))
    for _ in range(2):
        assert site.tick().returncode == 0
        site.now += 900
    assert site.report()["offer"] is None
    assert [line.split(" | ")[0] for line in site.told()] == ["CRIT signature-5"]
    site.now += 86400
    site.tick()
    assert len(site.told()) == 2


def test_a_release_that_needs_newer_host_files_waits_and_says_so(site):
    site.upload(host_version=99)
    assert site.tick().returncode == 0
    offer = site.report()["offer"]
    assert offer["sequence"] == 5 and offer["needs_host_files"]
    assert site.told()[0].startswith("WARN host-files-5 | r200 waits for IT")
    # The page does not offer the button; pressed all the same, it does not start.
    site.press()
    site.now += 60
    site.tick()
    assert site.serves(OLD_TAG) and site.heard() == ["NOT_STARTED WITHDRAWN"]


def _signed_once(site: Site, sequence: int = 5, **change) -> Path:
    """What sign-release.yml leaves at GitHub: `test-<N>`, which no person published."""
    site.settings(UPDATE_SIGNATURES="1")
    site.upload(sequence, tag=f"test-{sequence}", **change)
    there = site.fake / "web" / f"test-{sequence}"
    for name in ("publication.json", "publication.json.sig"):
        (there / name).unlink()
    for name in ("release.json", "release.json.sig"):
        (there / name).rename(there / f"live-{name}")
        (there / name).write_text("the document for a test server")
    return there / "live-release.json"


def test_with_one_signature_what_github_signed_is_offered_and_waits_for_the_press(site):
    document = _signed_once(site)
    assert site.tick().returncode == 0
    offer = site.report()["offer"]
    assert (offer["sequence"], offer["version"], offer["urgent"]) == (5, "r200", False)
    assert site.serves(OLD_TAG)
    assert not [url for url in site.asked() if "publication" in url]

    site.press(fingerprint=hashlib.sha256(document.read_bytes()).hexdigest())
    done = site.tick()
    assert done.returncode == 0, done.stdout + done.stderr
    assert site.serves(NEW_TAG)
    assert site.heard() == ["STARTED", "WATCHING ", "INSTALLED "]


def test_with_one_signature_a_return_calls_off_the_update_that_has_not_run(site):
    _signed_once(site, 5)
    assert site.tick().returncode == 0 and site.report()["offer"]["sequence"] == 5
    back = {"is_return": True, "migrations": [], "follows": [NEW]}
    _signed_once(site, 6, revision=OLD, image=_image_of(OLD), **back)
    site.now += 900
    done = site.tick()
    assert done.returncode == 0 and "called off" in done.stdout, done.stdout + done.stderr
    assert site.report()["offer"] is None


def test_with_two_signatures_a_release_nobody_published_is_not_seen(site):
    _signed_once(site)
    site.settings()
    assert site.tick().returncode == 0
    assert site.report()["offer"] is None and site.told() == []


def test_no_contact_is_told_after_three_days(site):
    site.put("offline")
    assert site.tick().returncode == 0
    site.now += 2 * 86400
    site.tick()
    assert site.told() == []
    site.now += 86400
    site.tick()
    assert site.told() == ["WARN no-contact | no contact with GitHub for 3 days | warning"]


def test_a_failed_update_is_told_and_not_tried_again(site):
    site.upload()
    site.put("fail-migrate")
    site.press()
    assert site.tick().returncode == 4
    assert site.serves(OLD_TAG) and site.heard() == ["STARTED", "WENT_BACK "]
    assert site.told()[-1].startswith("WARN back-5 | the previous version is running again")
    assert "nothing to install" in site.tick().stdout
    assert site.report()["offer"] is None


def test_an_interrupted_update_is_finished_first_even_when_paused(site):
    site.upload()
    site.put("die-migrate")
    site.press()
    site.tick()
    assert "web" not in site.running()
    (site.state / "PAUSED").touch()
    assert site.tick().returncode == 4
    assert site.serves(OLD_TAG) and site.heard() == ["STARTED", "WENT_BACK "]
    assert "paused" in site.tick().stdout


def test_a_person_is_asked_for_once_a_day_and_nothing_else_happens(site):
    site.upload()
    site.put("fail-migrate")
    site.put("fail-pg_restore")
    site.press()
    assert site.tick().returncode == 5
    asked = len(site.asked())
    assert site.tick().returncode == 0
    assert len(site.asked()) == asked
    assert len(site.told()) == 2 and site.told()[1].startswith("CRIT needs-a-person")
    # The site is closed; the app hears it when it is up again.
    assert (site.state / "answer").read_text("utf-8").split()[1] == "FAILED"


def test_a_test_server_tells_nobody_and_keeps_its_last_two_sets(site):
    sets = [site.root / "backups" / "sets" / f"2026122{n}T000000Z" for n in range(3)]
    for path in sets:
        path.mkdir(parents=True)
    outside = site.root / "backups" / "elsewhere"
    outside.mkdir()
    _write(site.state / "sets", "".join(f"{path}\n" for path in [outside, *sets]))
    key = (site.root / "signers").read_text(encoding="utf-8").replace("live", "test")
    _write(site.root / "signers", key)
    _write(site.data / "config" / "juristid.env", "JURISTID_INSTANCE_ROLE=test\n")
    site.settings(UPDATE_KEY_CLASS="test")
    site.key_class = "test"
    site.upload(tag="test-5", key_class="test")
    site.press()
    done = site.tick()
    assert done.returncode == 0, done.stdout + done.stderr
    assert site.serves(NEW_TAG)
    assert site.told() == []
    # The new set and the newest of the old ones stay; what is no set of its own is left alone.
    assert [path.exists() for path in sets] == [False, False, True]
    assert outside.exists()
