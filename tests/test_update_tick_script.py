"""`scripts/deploy/juristid-update-tick.sh` against a fake GitHub (docs/adr/0274).

The fake `curl` serves files from a folder. Everything behind it is real or is the fake of
`tests/test_update_script.py`: the signatures, the updater and its way back.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from tests.test_release_json import NEW, OLD, _image, needs_tools
from tests.test_update_script import DAY, NEW_TAG, NIGHT, OLD_TAG, Server, _write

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


def test_an_ordinary_release_is_fetched_by_day_and_installed_at_night(site):
    site.upload()
    site.now = DAY
    done = site.tick()
    assert done.returncode == 0 and "waits for its time" in done.stdout, done.stdout + done.stderr
    assert site.serves(OLD_TAG) and site.told() == []
    fetched = len(site.asked())
    site.now = NIGHT
    done = site.tick()
    assert done.returncode == 0, done.stdout + done.stderr
    assert site.serves(NEW_TAG)
    assert len(site.asked()) == fetched + 1  # the list, and nothing twice
    assert site.told() == ["INFO installed-5 | r200 is installed | normal"]
    assert not (site.state / "downloads").exists()
    # And then there is nothing more to do.
    assert "nothing to install" in site.tick().stdout


@pytest.mark.parametrize(
    ("change", "now", "goes"),
    [
        ({"kind": "urgent"}, DAY, True),
        ({"kind": "chosen", "not_before": "2026-12-25T11:30:00Z"}, DAY, True),
        ({"kind": "chosen", "not_before": "2026-12-25T12:30:00Z"}, DAY, False),
        ({"kind": "chosen", "not_before": "2026-12-25T09:30:00Z"}, DAY, False),
        ({"kind": "chosen", "not_before": "2026-12-24T09:30:00Z"}, NIGHT, True),
    ],
)
def test_every_kind_has_its_own_moment(site, change, now, goes):
    site.upload(**change)
    site.now = now
    assert site.tick().returncode == 0
    assert site.serves(NEW_TAG if goes else OLD_TAG)


def test_a_missed_release_that_changes_data_waits_and_says_so(site):
    steps = {"data_steps": [["apply_list"]], "kind": "chosen"}
    site.upload(not_before="2026-12-24T09:30:00Z", **steps)
    for _ in range(2):
        assert site.tick().returncode == 0
    assert site.serves(OLD_TAG)
    assert [line.split(" | ")[0] for line in site.told()] == ["WARN missed-5"]
    # Published again with a new time, it goes.
    site.upload(6, not_before="2026-12-25T01:30:00Z", **steps)
    assert site.tick().returncode == 0
    assert site.serves(NEW_TAG)


def test_night_hours_may_pass_midnight(site):
    site.settings(UPDATE_NIGHT_FROM="23:30", UPDATE_NIGHT_UNTIL="02:30")
    site.upload()
    assert site.tick().returncode == 0
    assert site.serves(NEW_TAG)


def test_the_newest_release_that_follows_the_running_version_goes_first(site):
    site.upload(5)
    site.upload(6, follows=[NEW], revision="c" * 40, image=_image_of("c" * 40))
    assert site.tick().returncode == 0
    assert site.serves(NEW_TAG)


def _image_of(revision: str) -> dict:
    short = revision[:12]
    return {
        **_image(tag=f"juristid-main-web:{short}", archive=f"juristid-main-web-{short}.tar.gz"),
    }


def test_an_approved_return_calls_off_the_update_that_has_not_run(site):
    site.upload(5)
    back = {"kind": "urgent", "is_return": True, "migrations": [], "follows": [NEW]}
    site.upload(6, revision=OLD, image=_image_of(OLD), **back)
    done = site.tick()
    assert done.returncode == 0 and "called off" in done.stdout, done.stdout + done.stderr
    assert site.serves(OLD_TAG)


def test_releases_for_another_class_are_not_even_fetched(site):
    site.upload(5, tag="test-5")
    assert "nothing to install" in site.tick().stdout
    assert len(site.asked()) == 1


def test_a_release_under_another_number_is_passed_over(site):
    site.upload(5, tag="live-9")
    assert site.tick().returncode == 0
    assert site.serves(OLD_TAG)


def test_a_release_that_nobody_published_waits_quietly(site):
    site.upload()
    for name in ("publication.json", "publication.json.sig"):
        (site.fake / "web" / "live-5" / name).unlink()
    done = site.tick()
    assert done.returncode == 0 and "is not complete yet" in done.stdout + done.stderr
    assert site.serves(OLD_TAG) and site.told() == []


@pytest.mark.parametrize("name", ["release.json", "publication.json"])
def test_a_false_signature_is_told_once_a_day_and_never_installed(site, name):
    site.upload()
    path = site.fake / "web" / "live-5" / name
    path.write_bytes(path.read_bytes().replace(b"live", b"lite"))
    for _ in range(2):
        assert site.tick().returncode == 0
    assert site.serves(OLD_TAG)
    assert [line.split(" | ")[0] for line in site.told()] == ["CRIT signature-5"]
    site.now += 86400
    site.tick()
    assert len(site.told()) == 2


def test_a_release_that_needs_newer_host_files_waits_and_says_so(site):
    site.upload(host_version=2)
    assert site.tick().returncode == 0
    assert site.serves(OLD_TAG)
    assert site.told()[0].startswith("WARN host-files-5 | an update waits for IT")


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
    assert site.tick().returncode == 4
    assert site.serves(OLD_TAG)
    assert site.told()[0].startswith("WARN back-5 | the previous version is running again")
    assert "nothing to install" in site.tick().stdout


def test_an_interrupted_update_is_finished_first_even_when_paused(site):
    site.upload()
    site.put("die-migrate")
    site.tick()
    assert "web" not in site.running()
    (site.state / "PAUSED").touch()
    assert site.tick().returncode == 4
    assert site.serves(OLD_TAG)
    assert "paused" in site.tick().stdout


def test_a_person_is_asked_for_once_a_day_and_nothing_else_happens(site):
    site.upload()
    site.put("fail-migrate")
    site.put("fail-pg_restore")
    assert site.tick().returncode == 5
    asked = len(site.asked())
    assert site.tick().returncode == 0
    assert len(site.asked()) == asked
    assert len(site.told()) == 1 and site.told()[0].startswith("CRIT needs-a-person")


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
    done = site.tick()
    assert done.returncode == 0, done.stdout + done.stderr
    assert site.serves(NEW_TAG)
    assert site.told() == []
    # The new set and the newest of the old ones stay; what is no set of its own is left alone.
    assert [path.exists() for path in sets] == [False, False, True]
    assert outside.exists()
