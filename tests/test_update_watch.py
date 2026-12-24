"""`tools/update_watch.py` and its workflow (docs/adr/0242): it reads, compares and
reports; it never changes a pin. The network is replaced by fakes here."""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import re
from pathlib import Path

import pytest
import yaml

from tools import update_watch as uw

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "update-watch.yml"
TODAY = dt.date(2026, 12, 7)
DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64


# -- versions ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("current", "newest", "kind"),
    [
        ("5.2.19", "5.2.20", "patch"),
        ("5.2.19", "6.1.4", "major"),
        ("0.3.7", "0.3.8", "patch"),
        ("0.3.7", "0.4.0", "minor"),
        ("2.0", "2.1", "minor"),
        ("2.0", "2.0", None),
        ("2.1", "2.0", None),
        ("1.0", "1.1rc1", None),  # a pre-release is not an update
        ("1.0", "", None),
    ],
)
def test_classify(current: str, newest: str, kind: str | None) -> None:
    assert uw.classify(current, newest) == kind


def test_a_newer_tag_must_have_the_same_shape() -> None:
    tags = ["2026.11.1", "2026.12.0", "2026.12.0-arm64", "latest", "2027.1", "v2026.12.5"]
    assert uw.newest_version_tag("2026.11.1", tags) == "2026.12.0"
    assert uw.newest_version_tag("v0.0.21", ["v0.0.21", "v0.0.22", "0.0.30", "v0.1"]) == "v0.0.22"
    assert uw.newest_version_tag("2026.12.0", tags) is None
    assert uw.newest_version_tag("18", ["19", "18.1"]) is None  # a major line is not a version tag


def test_an_image_variant_is_compared_with_its_own_variant_only() -> None:
    tags = ["1.5.6", "1.5.6-debian13-slim", "1.5.6_base-debian-unprivileged"]
    assert uw.newest_version_tag("1.5.5-debian-unprivileged", tags) is None
    newer = [*tags, "1.5.6-debian-unprivileged"]
    assert uw.newest_version_tag("1.5.5-debian-unprivileged", newer) == newer[-1]
    assert uw.newest_version_tag("1.5.5", newer) == "1.5.6"
    # A language line is not a version tag, with a variant or without.
    assert uw.newest_version_tag("3.13-slim-trixie", ["3.14-slim-trixie"]) is None


# -- what is pinned ------------------------------------------------------------


def test_direct_dependencies_cover_every_group() -> None:
    pyproject = {
        "project": {"dependencies": ["Django>=5.2,<5.3", "psycopg[binary]>=3"]},
        "dependency-groups": {"dev": ["pytest>=8", {"include-group": "lint"}], "lint": ["ruff"]},
    }
    assert uw.direct_dependencies(pyproject) == {"django", "psycopg", "pytest", "ruff"}


def test_the_repository_pins_are_found() -> None:
    pins = {pin.reference: pin for pin in uw.image_pins(ROOT)}
    assert any(name.startswith("postgres:") for name in pins)
    assert any("cloudflared" in name for name in pins)
    assert any(name.startswith("python:") for name in pins)
    postgres = next(pin for name, pin in pins.items() if name.startswith("postgres:"))
    assert postgres.registry == "registry-1.docker.io"
    assert postgres.repository == "library/postgres"
    assert "docker-compose.yml" in postgres.where


def test_a_pin_names_its_registry_repository_and_tag() -> None:
    pin = uw.Pin("ghcr.io/astral-sh/uv:python3.13-trixie-slim", DIGEST_A, ("Dockerfile",))
    assert (pin.registry, pin.repository, pin.tag) == (
        "ghcr.io",
        "astral-sh/uv",
        "python3.13-trixie-slim",
    )
    hub = uw.Pin("cloudflare/cloudflared:2026.11.1", DIGEST_A, ("compose.yml",))
    assert (hub.registry, hub.repository, hub.tag) == (
        "registry-1.docker.io",
        "cloudflare/cloudflared",
        "2026.11.1",
    )


# -- findings ------------------------------------------------------------------


class FakeRegistry(uw.Registry):
    def __init__(
        self, digests: dict[str, str], tags: dict[str, list[str]], broken: set[str] = frozenset()
    ) -> None:
        super().__init__()
        self._digests, self._tags, self._broken = digests, tags, broken

    def digest(self, pin: uw.Pin) -> str | None:
        if pin.reference in self._broken:
            raise OSError("down")
        return self._digests.get(pin.reference, pin.digest)

    def tags(self, pin: uw.Pin, pages: int = 20) -> list[str]:
        return self._tags.get(pin.reference, [])


def _world(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\ndependencies = ["django>=5.2", "nh3"]\n'
        '[dependency-groups]\ndev = ["pytest"]\n',
        encoding="utf-8",
    )
    registry = 'source = { registry = "https://pypi.org/simple" }'
    packages = [("django", "5.2.19"), ("nh3", "0.3.8"), ("pytest", "9.1.1"), ("asgiref", "3.0")]
    lock = "version = 1\n" + "".join(
        f'[[package]]\nname = "{name}"\nversion = "{version}"\n{registry}\n'
        for name, version in packages
    )
    lock += '[[package]]\nname = "x"\nversion = "0.1"\nsource = { editable = "." }\n'
    (tmp_path / "uv.lock").write_text(lock, encoding="utf-8")
    (tmp_path / "Dockerfile").write_text(
        f"FROM python:3.13-slim-trixie@{DIGEST_A} AS runtime\n", encoding="utf-8"
    )
    (tmp_path / "deploy" / "main").mkdir(parents=True)
    (tmp_path / "deploy" / "main" / "compose.yml").write_text(
        f"services:\n  db:\n    image: postgres:18@{DIGEST_A}\n"
        f"  tunnel:\n    image: cloudflare/cloudflared:2026.11.1@{DIGEST_A}\n"
        "  web:\n    image: juristid-main-web:${TAG:-local}\n",
        encoding="utf-8",
    )
    audit = {
        "dependencies": [
            {
                "name": "django",
                "version": "5.2.19",
                "vulns": [{"id": "PYSEC-1", "fix_versions": ["5.2.20"]}],
            },
            {"name": "nh3", "version": "0.3.8", "vulns": []},
        ]
    }
    (tmp_path / "audit-runtime.json").write_text(json.dumps(audit), encoding="utf-8")
    (tmp_path / "audit-dev.json").write_text(json.dumps(audit), encoding="utf-8")
    return tmp_path


def _collect(root: Path, registry: uw.Registry | None = None) -> uw.Findings:
    newest = {"django": "6.1.4", "nh3": "0.3.8", "pytest": "9.2.0", "asgiref": "9.9"}
    return uw.collect(
        root,
        [root / "audit-runtime.json", root / "audit-dev.json"],
        pypi_releases_of=lambda name: [newest[name]],
        registry=registry
        or FakeRegistry(
            {"postgres:18": DIGEST_B}, {"cloudflare/cloudflared:2026.11.1": ["2026.12.0"]}
        ),
    )


def test_collect_finds_advisories_updates_and_images(tmp_path: Path) -> None:
    findings = _collect(_world(tmp_path))
    assert findings.advisories == [
        {"package": "django", "version": "5.2.19", "id": "PYSEC-1", "fixed": "5.2.20"}
    ]
    assert findings.packages == [
        {"package": "django", "current": "5.2.19", "newest": "6.1.4", "kind": "major"},
        {"package": "pytest", "current": "9.1.1", "newest": "9.2.0", "kind": "minor"},
    ]  # asgiref is transitive: not listed; nh3 is current
    assert [(i["image"], i["kind"]) for i in findings.images] == [
        ("cloudflare/cloudflared:2026.11.1", "newer tag"),
        ("postgres:18", "rebuilt"),
    ]
    assert findings.errors == []
    assert findings.title(TODAY) == "Update watch: 1 security, 4 updates (2026-12-07)"


def test_a_lookup_that_fails_is_reported_not_hidden(tmp_path: Path) -> None:
    root = _world(tmp_path)
    (root / "audit-dev.json").unlink()
    findings = _collect(root, FakeRegistry({}, {}, broken={"postgres:18"}))
    assert "registry lookup for postgres:18 failed: OSError" in findings.errors
    assert "audit report audit-dev.json unreadable: FileNotFoundError" in findings.errors
    assert "## Could not check" in uw.render(findings, TODAY)


def test_the_title_is_what_the_host_monitor_reads() -> None:
    findings = uw.Findings()
    assert uw.TITLE_RE.match(findings.title(TODAY))
    findings.packages.append({"package": "x", "current": "1", "newest": "2", "kind": "major"})
    assert findings.title(TODAY) == "Update watch: 0 security, 1 update (2026-12-07)"
    monitor = (ROOT / "scripts" / "deploy" / "juristid-monitor.sh").read_text(encoding="utf-8")
    assert "Update watch: ([0-9]+) security, ([0-9]+) updates? " in monitor


def test_the_report_carries_only_names_and_versions(tmp_path: Path) -> None:
    report = uw.render(_collect(_world(tmp_path)), TODAY)
    assert "PYSEC-1" in report and "6.1.4" in report and "2026.12.0" in report
    assert "nothing here is updated automatically" in report
    assert str(tmp_path) not in report


# -- vendored browser files (audit A-29) ---------------------------------------


def test_the_committed_htmx_is_the_one_recorded() -> None:
    (htmx,) = [f for f in uw.vendored_files(ROOT) if f.name == "htmx"]
    assert htmx.path == "static/vendor/htmx.min.js"
    assert hashlib.sha256((ROOT / htmx.path).read_bytes()).hexdigest() == htmx.sha256
    assert f'version:"{htmx.version}"' in (ROOT / htmx.path).read_text(encoding="utf-8")


def test_every_vendored_script_is_recorded_with_its_hash() -> None:
    recorded = {f.path: f for f in uw.vendored_files(ROOT)}
    committed = {p.relative_to(ROOT).as_posix() for p in (ROOT / "static/vendor").rglob("*.js")}
    assert committed == set(recorded)
    for path, item in recorded.items():
        assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == item.sha256


def _vendored_world(tmp_path: Path, content: bytes = b"htmx 2.0.4") -> Path:
    root = _world(tmp_path)
    (root / "static" / "vendor").mkdir(parents=True)
    (root / "static" / "vendor" / "htmx.min.js").write_bytes(content)
    (root / "tools").mkdir()
    (root / "tools" / "vendored.toml").write_text(
        '[[file]]\nname = "htmx"\npath = "static/vendor/htmx.min.js"\nversion = "2.0.4"\n'
        f'sha256 = "{hashlib.sha256(b"htmx 2.0.4").hexdigest()}"\nnpm_package = "htmx.org"\n',
        encoding="utf-8",
    )
    return root


def _collect_vendored(root: Path, releases_of: object) -> uw.Findings:
    return uw.collect(
        root,
        [],  # no advisory: the exit code below is the lookup's alone
        pypi_releases_of=lambda _name: [],
        registry=FakeRegistry({}, {}),
        releases_of=releases_of,  # type: ignore[arg-type]
    )


def test_a_newer_supported_release_is_listed_as_an_update(tmp_path: Path) -> None:
    findings = _collect_vendored(
        _vendored_world(tmp_path), lambda _: ["2.0.3", "2.0.4", "2.0.11", "2.1.0-beta1"]
    )
    assert findings.vendored == [
        {
            "name": "htmx",
            "path": "static/vendor/htmx.min.js",
            "current": "2.0.4",
            "newest": "2.0.11",
            "kind": "patch",
        }
    ]
    assert findings.errors == []
    assert "| htmx (static/vendor/htmx.min.js) | 2.0.4 | 2.0.11 | patch |" in uw.render(
        findings, TODAY
    )


def test_a_new_major_is_listed_beside_the_same_line_update(tmp_path: Path) -> None:
    findings = _collect_vendored(_vendored_world(tmp_path), lambda _: ["2.0.11", "3.0.0"])
    assert [(v["newest"], v["kind"]) for v in findings.vendored] == [
        ("2.0.11", "patch"),
        ("3.0.0", "major"),
    ]


def test_npm_offers_nothing_above_the_latest_dist_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    document = {"dist-tags": {"latest": "2.0.11", "next": "4.0.2"}}
    document["versions"] = {v: {} for v in ("2.0.4", "2.0.11", "4.0.0-beta1", "4.0.2")}

    monkeypatch.setattr(uw, "_open", lambda _request: io.BytesIO(json.dumps(document).encode()))
    assert uw.npm_releases("htmx.org") == ["2.0.4", "2.0.11", "4.0.0-beta1"]


def test_a_vendored_file_that_changed_without_its_record_is_not_hidden(tmp_path: Path) -> None:
    findings = _collect_vendored(
        _vendored_world(tmp_path, content=b"edited by hand"), lambda _: ["2.0.4"]
    )
    assert any("no longer matches the sha256" in e for e in findings.errors)


def test_an_upstream_that_does_not_answer_turns_the_run_red(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def down(_name: str) -> list[str]:
        raise OSError("down")

    root = _vendored_world(tmp_path)
    findings = _collect_vendored(root, down)
    assert findings.errors == ["npm lookup for htmx.org failed: OSError"]
    assert "## Could not check" in uw.render(findings, TODAY)
    monkeypatch.setattr(uw, "collect", lambda *_, **_kw: findings)
    assert uw.main(["--root", str(root)]) == 2
    assert "::error title=Update watch could not check::npm lookup" in capsys.readouterr().out


# -- the issue -----------------------------------------------------------------


class FakeGitHub(uw.GitHub):
    def __init__(self, issues: list[dict]) -> None:
        super().__init__("example/juristid", "token")
        self.issues = issues
        self.calls: list[tuple[str, str, dict | None]] = []

    def call(self, method: str, path: str, body: dict | None = None) -> object:
        self.calls.append((method, path, body))
        return self.issues if method == "GET" else {}


def test_the_first_run_creates_the_issue(tmp_path: Path) -> None:
    findings = _collect(_world(tmp_path))
    github = FakeGitHub([])
    assert uw.publish(github, findings, uw.render(findings, TODAY), TODAY) == "created"
    method, path, body = github.calls[-1]
    assert (method, path, body["labels"]) == ("POST", "/issues", ["update-watch"])


def test_a_changed_week_comments_and_an_unchanged_one_only_edits(tmp_path: Path) -> None:
    findings = _collect(_world(tmp_path))
    report = uw.render(findings, TODAY)
    changed = FakeGitHub([{"number": 7, "body": "<!-- update-watch-fingerprint: 0000 -->"}])
    assert uw.publish(changed, findings, report, TODAY) == "changed"
    assert [c[0] for c in changed.calls] == ["GET", "PATCH", "POST"]
    same = FakeGitHub([{"number": 7, "body": report}])
    assert uw.publish(same, findings, report, TODAY) == "unchanged"
    assert [c[0] for c in same.calls] == ["GET", "PATCH"]


def test_an_open_advisory_fails_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _world(tmp_path)
    findings = _collect(root)
    monkeypatch.setattr(uw, "collect", lambda *_, **_kw: findings)
    assert uw.main(["--root", str(root)]) == 1
    monkeypatch.setattr(uw, "collect", lambda *_, **_kw: uw.Findings())
    assert uw.main(["--root", str(root)]) == 0


# -- the workflow --------------------------------------------------------------


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_it_runs_daily_and_on_demand_only() -> None:
    on = _workflow().get(True) or _workflow().get("on")
    assert set(on) == {"schedule", "workflow_dispatch"}
    assert on["schedule"] == [{"cron": "30 2 * * *"}]


def test_it_may_read_the_code_and_write_issues_only() -> None:
    workflow = _workflow()
    assert workflow["permissions"] == {"contents": "read", "issues": "write"}
    assert all("permissions" not in job for job in workflow["jobs"].values())


def test_it_never_changes_the_repository() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    for forbidden in ("git push", "git commit", "pulls", "uv lock", "gh pr", "contents: write"):
        assert forbidden not in text
    (job,) = _workflow()["jobs"].values()
    run = "\n".join(step.get("run", "") for step in job["steps"])
    assert re.search(r"tools/update_watch\.py", run)
    assert "pip-audit==2.9.0" in job["env"]["PIP_AUDIT"]


# -- the release line, decisions, and what the others read (12.12.2026) --------


def test_a_fix_in_the_locked_line_is_not_hidden_by_a_newer_major() -> None:
    # 7.12.2026: the watch compared 5.2.19 with PyPI's newest (6.1.4) only, and the
    # 5.2.20 security release never appeared.
    releases = ["5.2.18", "5.2.19", "5.2.20", "6.0.3", "6.1.4", "6.2a1"]
    assert uw.candidates("5.2.19", releases) == ["5.2.20", "6.1.4"]
    assert uw.candidates("6.1.4", releases) == []
    assert uw.candidates("1.4.2", ["1.4.3", "1.5.0", "1.5.2"]) == ["1.4.3", "1.5.2"]


def _with_policy(root: Path) -> Path:
    (root / "tools").mkdir(exist_ok=True)
    (root / "tools" / "update_policy.toml").write_text(
        '[[hold]]\npackage = "Django"\nstay_on = "5.2"\nnext = "6.2"\nreason = "LTS only"\n',
        encoding="utf-8",
    )
    return root


def _collect_releases(root: Path, releases: dict[str, list[str]]) -> uw.Findings:
    return uw.collect(
        root,
        [],
        pypi_releases_of=lambda name: releases.get(name, []),
        registry=FakeRegistry({}, {}),
    )


def test_a_held_major_is_named_not_counted(tmp_path: Path) -> None:
    root = _with_policy(_world(tmp_path))
    findings = _collect_releases(root, {"django": ["5.2.19", "5.2.20", "6.1.4"]})
    assert findings.packages == [
        {"package": "django", "current": "5.2.19", "newest": "5.2.20", "kind": "patch"}
    ]
    assert findings.held == [
        {"package": "django", "current": "5.2.19", "newest": "6.1.4", "reason": "LTS only"}
    ]
    assert findings.title(TODAY) == "Update watch: 0 security, 1 update (2026-12-07)"
    assert "## Held by decision" in uw.render(findings, TODAY)
    # The next LTS counts again.
    later = _collect_releases(root, {"django": ["5.2.19", "6.2.1"]})
    assert [p["newest"] for p in later.packages] == ["6.2.1"] and later.held == []


def test_the_shipped_policy_holds_django_on_its_lts() -> None:
    hold = uw.update_holds(ROOT)["django"]
    assert hold.holds("6.1.4") and hold.holds("6.0.1")
    assert not hold.holds("5.2.20") and not hold.holds("6.2.0")


def test_the_inventory_lists_everything_looked_at(tmp_path: Path) -> None:
    findings = _collect(_world(tmp_path))
    by_name = {(e["kind"], e["name"]): e for e in findings.inventory}
    assert by_name[("python", "django")]["status"] == "advisory"
    assert by_name[("python", "nh3")] == {
        "kind": "python",
        "name": "nh3",
        "current": "0.3.8",
        "newest": "",
        "status": "current",
    }
    assert by_name[("python", "pytest")]["status"] == "update"
    assert by_name[("image", "postgres:18")]["status"] == "update"
    assert by_name[("image", "python:3.13-slim-trixie")]["status"] == "current"
    assert ("python", "asgiref") not in by_name  # transitive


def test_the_issue_carries_a_summary_line_and_the_data(tmp_path: Path) -> None:
    findings = _collect(_world(tmp_path))
    report = uw.render(findings, TODAY)
    (summary,) = uw.SUMMARY_RE.findall(report)
    assert summary.startswith("SECURITY django 5.2.19 PYSEC-1; django 5.2.19->6.1.4")
    assert "image postgres:18 rebuilt" in summary
    (data,) = uw.DATA_RE.findall(report)
    assert ">" not in data  # escaped: it cannot end the comment
    document = json.loads(data)
    assert document["date"] == "2026-12-07"
    assert document["fingerprint"] == findings.fingerprint()
    assert {e["name"] for e in document["inventory"]} >= {"django", "postgres:18"}
    assert uw.Findings().summary() == "nothing to update"


def test_a_long_summary_is_cut_and_stays_one_safe_line() -> None:
    findings = uw.Findings()
    findings.packages = [
        {"package": f"p{n}-->x", "current": "1.0", "newest": "1.1", "kind": "minor"}
        for n in range(100)
    ]
    line = findings.summary()
    assert len(line) <= uw.SUMMARY_LIMIT and line.endswith("...")
    assert "-->" not in line and "\n" not in line


def test_pypi_releases_skip_fully_yanked_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    document = {
        "releases": {
            "1.0": [{"yanked": False}],
            "1.1": [{"yanked": True}],
            "1.2": [],
            "1.3": [{"yanked": True}, {"yanked": False}],
        }
    }
    monkeypatch.setattr(uw, "_open", lambda _request: io.BytesIO(json.dumps(document).encode()))
    assert uw.pypi_releases("x") == ["1.0", "1.3"]


# -- the projects' own advisories (22.12.2026) ---------------------------------


@pytest.mark.parametrize(
    ("version", "ranges", "inside"),
    [
        ("7.2.0", "< 7.4.2", True),
        ("7.4.2", "< 7.4.2", False),
        ("0.58.3", ">=0.34.0, <=0.58.3", True),
        ("0.59.0", ">= 0.34.0,<= 0.58.3", False),
        ("2.0", "<= 2.0.0", True),
        ("3.1", "< 2.0 || >= 3.0, < 3.2", True),
        ("2.5", "< 2.0 || >= 3.0, < 3.2", False),
        ("1.0", "all versions", None),
        ("1.0", "", None),
    ],
)
def test_an_advisory_range_is_read(version: str, ranges: str, inside: bool | None) -> None:
    assert uw.in_range(version, ranges) is inside


def _advisory(ghsa: str, ranges: str, fixed: str = "", **more: object) -> dict:
    vulnerability = {
        "package": {"ecosystem": "pip", "name": more.pop("name", "asgiref")},
        "vulnerable_version_range": ranges,
        "patched_versions": fixed,
    }
    return {"ghsa_id": ghsa, "cve_id": None, "vulnerabilities": [vulnerability], **more}


def test_an_unreadable_range_is_decided_by_the_fixed_release() -> None:
    published = [_advisory("GHSA-a", "everything", "9.1"), _advisory("GHSA-b", "everything", "1.0")]
    assert [a["id"] for a in uw.affecting_advisories("asgiref", "3.0", published)] == ["GHSA-a"]


def test_a_range_without_an_end_stops_at_the_fixed_release() -> None:
    published = [_advisory("GHSA-a", ">= 1.8", ">=38.0.3"), _advisory("GHSA-b", ">= 1.8", "51.0")]
    assert [a["id"] for a in uw.affecting_advisories("asgiref", "50.0.0", published)] == ["GHSA-b"]


def test_a_range_with_an_end_is_not_overruled_by_an_older_fix() -> None:
    published = [
        _advisory("GHSA-a", ">= 7.0, <= 7.2.0", "6.9.5"),
        _advisory("GHSA-b", "= 7.2.0", "6.9.5"),
        _advisory("GHSA-c", ">= 7.0", "6.9.5"),
    ]
    found = uw.affecting_advisories("asgiref", "7.2.0", published)
    assert [a["id"] for a in found] == ["GHSA-a", "GHSA-b"]


def test_a_withdrawn_or_foreign_advisory_is_not_listed() -> None:
    published = [
        _advisory("GHSA-a", "< 9", withdrawn_at="2026-12-01T00:00:00Z"),
        _advisory("GHSA-b", "< 9", name="another"),
    ]
    assert uw.affecting_advisories("asgiref", "3.0", published) == []


def test_a_project_advisory_pip_audit_missed_is_listed_once(tmp_path: Path) -> None:
    root = _world(tmp_path)
    before = _collect(root).advisories
    (known,) = {a["id"] for a in before}
    package = before[0]["package"]

    def advisories_of(name: str) -> list[dict]:
        if name != uw.normalise(package):
            return []
        return [
            _advisory("GHSA-same", "< 99", "99.0", name=package, cve_id=known),
            _advisory("GHSA-new", "< 99", "99.0", name=package),
        ]

    findings = uw.collect(
        root,
        [root / "audit-runtime.json"],
        pypi_releases_of=lambda _name: [],
        registry=FakeRegistry({}, {}),
        advisories_of=advisories_of,
    )
    assert [a["id"] for a in findings.advisories] == sorted(["GHSA-new", known])
    assert all("aliases" not in a for a in findings.advisories)


def test_an_assessed_advisory_is_named_until_a_fix_exists(tmp_path: Path) -> None:
    root = _world(tmp_path)
    (root / "tools").mkdir(exist_ok=True)
    (root / "tools" / "update_policy.toml").write_text(
        '[[assessed]]\npackage = "nh3"\nadvisory = "GHSA-a"\nreason = "not called"\n',
        encoding="utf-8",
    )

    def collect(fixed: str) -> uw.Findings:
        return uw.collect(
            root,
            [],
            pypi_releases_of=lambda _name: [],
            registry=FakeRegistry({}, {}),
            advisories_of=lambda name: (
                [_advisory("GHSA-a", "< 99", fixed, name="nh3")] if name == "nh3" else []
            ),
        )

    open_one = collect("")
    assert open_one.advisories == []
    assert "| GHSA-a | not called |" in uw.render(open_one, TODAY)
    assert "assessed" not in json.loads(open_one.data(TODAY))
    assert [a["id"] for a in collect("98.0").advisories] == ["GHSA-a"]


def test_a_failed_advisory_lookup_is_named(tmp_path: Path) -> None:
    def broken(_name: str) -> list[dict]:
        raise OSError

    findings = uw.collect(
        _world(tmp_path),
        [],
        pypi_releases_of=lambda _name: [],
        registry=FakeRegistry({}, {}),
        advisories_of=broken,
    )
    assert any("advisory lookup for django failed" in e for e in findings.errors)


def test_the_source_link_names_the_repository() -> None:
    assert (
        uw.github_repository(
            {
                "project_urls": {
                    "Funding": "https://github.com/sponsors/someone",
                    "Homepage": "https://example.org",
                    "Source": "https://github.com/py-pdf/pypdf.git",
                }
            }
        )
        == "py-pdf/pypdf"
    )
    assert uw.github_repository({"project_urls": None, "home_page": "https://example.org"}) is None
