"""Which updates exist for what Juristid runs, and which advisories name it.

Run once a week by `.github/workflows/update-watch.yml` (docs/adr/0242). It only
reads and reports: it never edits a pin, opens a pull request or updates anything.

WHAT IT LOOKS AT

* Python packages: the direct dependencies in `pyproject.toml` (every group),
  each at its version in `uv.lock`, against the newest release on PyPI. A newer
  release is listed as a patch/minor or a major update. Django is one of them.
* Advisories: the pip-audit JSON reports the workflow writes for the locked
  runtime and development sets (the same auditor and version as `ci.yml`).
* The projects' own advisories: every locked package's GitHub repository (named
  on PyPI) is asked for the advisories it published. A project publishes there
  first; the databases pip-audit reads follow days later (22.12.2026: pypdf and
  extract-msg had published fixes pip-audit did not know).
* Container images: every `image@sha256:` pin in the Dockerfile, the Compose
  files and the workflows (PostgreSQL, the Python and uv base images,
  cloudflared, the MCP tunnel client, the Trivy scanner). The registry's
  current digest for the same tag is compared with the pin: a different
  digest is a rebuilt image (for `postgres:18` and
  `python:3.13-slim-trixie` that is how a PostgreSQL or Python minor/patch
  release or a Debian security rebuild arrives). For a tag that is a version
  number (`2026.11.1`, `v0.0.21`) a newer version tag is listed too.
* Vendored browser files (audit A-29): every entry in `tools/vendored.toml`
  (today htmx in `static/vendor/`). The committed file must still have the
  recorded sha256, and the npm registry is asked for the newest release: in
  the same major line (the supported upgrade) and overall (a new major).

What it cannot see: the host (Unraid, Docker Engine). The host monitor's weekly
digest names their installed versions; Unraid's own update notification says
when a new one exists (docs/alerts.md).

WHAT LEAVES THE RUNNER

Only package and image names, which are public in this repository already.

HOW IT REPORTS

A Markdown report (the run's summary) and one rolling GitHub issue labelled
`update-watch`, whose title the host monitor reads:
«Update watch: N security, M updates (YYYY-MM-DD)». A comment is added when the
findings change, so a new finding reaches the owner's GitHub notifications; an
unchanged week edits the body quietly. The process exits 1 when an advisory is
open, so the scheduled run is red and GitHub mails its failure. A lookup that
failed (PyPI, a registry, npm, an unreadable audit report, a vendored file that
no longer matches its hash) is listed under «Could not check» and exits 2, so an
upstream that stops answering also turns the run red instead of reading as
«nothing new».

Standard library only (the runner's Python): no install before it runs.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TIMEOUT = 20
USER_AGENT = "juristid-update-watch"
LABEL = "update-watch"
VENDORED = Path("tools") / "vendored.toml"
POLICY = Path("tools") / "update_policy.toml"
#: One line the host monitor sends when the findings change, and the whole result for
#: Haldus → Uuendused, both inside HTML comments of the issue body.
SUMMARY_RE = re.compile(r"<!-- update-watch-summary: (.*?) -->")
DATA_RE = re.compile(r"<!-- update-watch-data: (\{.*?\}) -->", re.S)
SUMMARY_LIMIT = 600
NO_FIX = "no fixed release yet"
TITLE_RE = re.compile(r"^Update watch: (\d+) security, (\d+) updates? \((\d{4}-\d{2}-\d{2})\)$")
FINGERPRINT_RE = re.compile(r"<!-- update-watch-fingerprint: ([0-9a-f]*) -->")
IMAGE_RE = re.compile(
    r"""^\s*(?:FROM\s+|(?:image|[A-Z_]*IMAGE):\s*["']?)([^\s"'@]+)@(sha256:[0-9a-f]{64})""", re.M
)
#: A version tag; an image variant («1.5.5-debian-unprivileged») only on a full x.y.z, so that
#: a language line («3.13-slim») stays a line.
VERSION_TAG_RE = re.compile(r"^(v?)(\d+\.\d+(?:\.\d+)+(?=-|$)|\d+(?:\.\d+)+$)(-[a-z][a-z0-9.-]*)?$")
MANIFEST_ACCEPT = ", ".join(
    [
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    ]
)

# -- what is pinned ------------------------------------------------------------


def normalise(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def direct_dependencies(pyproject: dict) -> set[str]:
    """The names the project asks for itself, in every group (PEP 508 heads only)."""
    specs: list[str] = list(pyproject.get("project", {}).get("dependencies", []))
    for group in pyproject.get("dependency-groups", {}).values():
        specs.extend(item for item in group if isinstance(item, str))
    for group in pyproject.get("project", {}).get("optional-dependencies", {}).values():
        specs.extend(group)
    names = set()
    for spec in specs:
        match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", spec)
        if match:
            names.add(normalise(match.group(1)))
    return names


def locked_versions(lock: dict) -> dict[str, str]:
    """Registry packages in `uv.lock`, by normalised name."""
    versions = {}
    for package in lock.get("package", []):
        if "registry" in package.get("source", {}) and "version" in package:
            versions[normalise(package["name"])] = package["version"]
    return versions


@dataclass(frozen=True)
class Pin:
    reference: str  # e.g. postgres:18, ghcr.io/astral-sh/uv:python3.13-trixie-slim
    digest: str
    where: tuple[str, ...]

    @property
    def registry(self) -> str:
        first = self.reference.split("/", 1)[0]
        return (
            first
            if "/" in self.reference and ("." in first or ":" in first)
            else "registry-1.docker.io"
        )

    @property
    def repository(self) -> str:
        name = self.reference.rsplit(":", 1)[0]
        if self.registry != "registry-1.docker.io":
            name = name.split("/", 1)[1]
        elif "/" not in name:
            name = f"library/{name}"
        return name

    @property
    def tag(self) -> str:
        return (
            self.reference.rsplit(":", 1)[1] if ":" in self.reference.split("/")[-1] else "latest"
        )


def image_pins(root: Path) -> list[Pin]:
    """Every image named with its digest: what runs, and what the workflows run it with."""
    files = sorted(
        [
            *root.glob("Dockerfile*"),
            root / "docker-compose.yml",
            *(root / "deploy").glob("**/compose*.yml"),
            *(root / ".github" / "workflows").glob("*.yml"),
        ]
    )
    found: dict[tuple[str, str], list[str]] = {}
    for path in files:
        if not path.is_file():
            continue
        for reference, digest in IMAGE_RE.findall(path.read_text(encoding="utf-8")):
            found.setdefault((reference, digest), []).append(str(path.relative_to(root)))
    return [
        Pin(reference, digest, tuple(sorted(set(where))))
        for (reference, digest), where in sorted(found.items())
    ]


@dataclass(frozen=True)
class Vendored:
    name: str
    path: str
    version: str
    sha256: str
    npm_package: str


def vendored_files(root: Path) -> list[Vendored]:
    manifest = root / VENDORED
    if not manifest.is_file():
        return []
    entries = tomllib.loads(manifest.read_text(encoding="utf-8")).get("file", [])
    return [
        Vendored(e["name"], e["path"], e["version"], e["sha256"], e["npm_package"]) for e in entries
    ]


# -- versions ------------------------------------------------------------------


def version_key(version: str) -> tuple[int, ...] | None:
    """A plain release (1.2.3) as numbers; None for anything else (rc, dev, post…)."""
    if not re.fullmatch(r"\d+(?:\.\d+)*", version):
        return None
    return tuple(int(part) for part in version.split("."))


def classify(current: str, newest: str) -> str | None:
    """'major', 'minor', 'patch' (same major.minor line), or None when nothing newer is a
    plain release."""
    have, want = version_key(current), version_key(newest)
    if want is None or have is None or want <= have:
        return None
    if want[0] != have[0]:
        return "major"
    return "patch" if len(have) > 2 and want[:2] == have[:2] else "minor"


def candidates(current: str, releases: Iterable[str]) -> list[str]:
    """The releases worth naming against `current`: the newest in its own line (same
    major.minor: how a security fix to a long-term line arrives), the newest in its major,
    and the newest overall; newer than `current`, plain releases only, without repeats.

    Comparing against the newest overall alone hid Django 5.2.20 behind 6.1.4 (7.12.2026)."""
    have = version_key(current)
    stable = [(key, r) for r in releases if (key := version_key(r)) is not None]
    if have is None or not stable:
        return []
    picks = [
        max((s for s in stable if s[0][:2] == have[:2]), default=None),
        max((s for s in stable if s[0][:1] == have[:1]), default=None),
        max(stable),
    ]
    return list(dict.fromkeys(r for pick in picks if pick and pick[0] > have for _, r in [pick]))


@dataclass(frozen=True)
class Hold:
    """A decision to stay on a line (tools/update_policy.toml): releases above `stay_on` and
    below `next` are listed as held, not as updates; `next` and above count again."""

    package: str
    stay_on: str
    next: str
    reason: str

    def holds(self, version: str) -> bool:
        key, line, until = version_key(version), version_key(self.stay_on), version_key(self.next)
        if key is None or line is None or until is None:
            return False
        return key[: len(line)] > line and key < until


def update_holds(root: Path) -> dict[str, Hold]:
    policy = root / POLICY
    if not policy.is_file():
        return {}
    entries = tomllib.loads(policy.read_text(encoding="utf-8")).get("hold", [])
    return {
        normalise(e["package"]): Hold(normalise(e["package"]), e["stay_on"], e["next"], e["reason"])
        for e in entries
    }


def assessed_advisories(root: Path) -> dict[tuple[str, str], str]:
    """Advisories read and found not to apply here ([[assessed]] in the policy): the reason
    by package and id. It holds only while no fixed release exists."""
    policy = root / POLICY
    if not policy.is_file():
        return {}
    entries = tomllib.loads(policy.read_text(encoding="utf-8")).get("assessed", [])
    return {(normalise(e["package"]), e["advisory"]): e["reason"] for e in entries}


def newest_version_tag(current: str, tags: Iterable[str]) -> str | None:
    """The highest tag shaped like `current` (same `v` prefix, same number of parts, same
    variant), if newer."""
    shape = VERSION_TAG_RE.match(current)
    if not shape:
        return None
    prefix, number, variant = shape.groups()
    parts = number.count(".")
    best = version_key(number)
    best_tag = None
    for tag in tags:
        match = VERSION_TAG_RE.match(tag)
        if not match or (match.group(1), match.group(3)) != (prefix, variant):
            continue
        if match.group(2).count(".") != parts:
            continue
        key = version_key(match.group(2))
        if key is not None and best is not None and key > best:
            best, best_tag = key, tag
    return best_tag


# -- findings ------------------------------------------------------------------


@dataclass
class Findings:
    advisories: list[dict] = field(default_factory=list)  # package, version, id, fixed
    packages: list[dict] = field(default_factory=list)  # package, current, newest, kind
    images: list[dict] = field(default_factory=list)  # image, kind, detail, where
    vendored: list[dict] = field(default_factory=list)  # name, path, current, newest, kind
    errors: list[str] = field(default_factory=list)
    #: Releases a decision keeps out (tools/update_policy.toml): named, not counted.
    held: list[dict] = field(default_factory=list)  # package, current, newest, reason
    #: Advisories with no fix that were read and do not apply (same file): named, not counted.
    assessed: list[dict] = field(default_factory=list)  # package, version, id, reason
    #: Everything that was looked at, current or not (Haldus → Uuendused lists it all):
    #: kind (python, image, vendored), name, current, newest (or ""), status.
    inventory: list[dict] = field(default_factory=list)

    def summary(self) -> str:
        """One line for the host monitor's message: names and versions only."""
        parts = [f"SECURITY {a['package']} {a['version']} {a['id']}" for a in self.advisories]
        parts += [f"{p['package']} {p['current']}->{p['newest']}" for p in self.packages]
        parts += [f"image {i['image']} {i['kind']}" for i in self.images]
        parts += [f"{v['name']} {v['current']}->{v['newest']}" for v in self.vendored]
        line = "; ".join(parts) or "nothing to update"
        line = re.sub(r"[^\x20-\x7e]|-->", "", line)
        return line if len(line) <= SUMMARY_LIMIT else line[: SUMMARY_LIMIT - 3] + "..."

    def data(self, today: dt.date) -> str:
        """The result as JSON for an HTML comment: `>` escaped, so it cannot end the comment."""
        document = {"date": today.isoformat(), "fingerprint": self.fingerprint(), **self.__dict__}
        del document["assessed"]  # in the report only: the application's reader has no place for it
        return json.dumps(document, sort_keys=True, separators=(",", ":")).replace(">", "\\u003e")

    @property
    def update_count(self) -> int:
        return len(self.packages) + len(self.images) + len(self.vendored)

    def fingerprint(self) -> str:
        """What changed week to week: the findings, not the date or a lookup failure."""
        keys = sorted(
            [f"adv:{a['package']}:{a['id']}" for a in self.advisories]
            + [f"pkg:{p['package']}:{p['newest']}" for p in self.packages]
            + [f"img:{i['image']}:{i['kind']}:{i['detail']}" for i in self.images]
            + [f"ven:{v['name']}:{v['newest']}" for v in self.vendored]
        )
        return hashlib.sha256("\n".join(keys).encode()).hexdigest()[:16] if keys else ""

    def title(self, today: dt.date) -> str:
        updates = self.update_count
        plural = "" if updates == 1 else "s"
        security = len(self.advisories)
        return f"Update watch: {security} security, {updates} update{plural} ({today:%Y-%m-%d})"


def advisories_from_audit(report: dict) -> list[dict]:
    found = []
    for dependency in report.get("dependencies", []):
        for vuln in dependency.get("vulns", []):
            found.append(
                {
                    "package": dependency.get("name", "?"),
                    "version": dependency.get("version", "?"),
                    "id": vuln.get("id", "?"),
                    "fixed": ", ".join(vuln.get("fix_versions", [])) or NO_FIX,
                    "aliases": list(vuln.get("aliases", [])),
                }
            )
    return found


def unread_by_audit(report: dict) -> list[str]:
    """The packages pip-audit could not look up: it names them, with why, beside the rest."""
    return [
        f"pip-audit could not check {dependency.get('name', '?')}: "
        f"{' '.join(str(dependency['skip_reason']).split())}"
        for dependency in report.get("dependencies", [])
        if dependency.get("skip_reason")
    ]


COMPARATOR_RE = re.compile(r"(<=|>=|<|>|==?)\s*v?(\d+(?:\.\d+)*)")
GITHUB_REPOSITORY_RE = re.compile(
    r"^https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?(?:[/#?].*)?$"
)


def in_range(version: str, ranges: str) -> bool | None:
    """Whether `version` is in an advisory's range («>= 0.34.0, <= 0.58.3», «||» between
    alternatives); None when the text is not such a range (a maintainer types it freely)."""
    have = version_key(version)
    if have is None:
        return None
    result = False
    for alternative in ranges.split("||"):
        inside = True
        for part in filter(None, (p.strip() for p in alternative.split(","))):
            match = COMPARATOR_RE.fullmatch(part)
            if not match:
                return None
            want = version_key(match.group(2)) or ()
            width = max(len(have), len(want))
            left = have + (0,) * (width - len(have))
            right = want + (0,) * (width - len(want))
            inside = inside and {
                "<": left < right,
                "<=": left <= right,
                ">": left > right,
                ">=": left >= right,
            }.get(match.group(1), left == right)
        if not alternative.strip():
            return None
        result = result or inside
    return result


def affecting_advisories(name: str, version: str, published: list[dict]) -> list[dict]:
    """The advisories a project published that cover the locked version.

    A range with an end decides. One without an end, or that cannot be read, is decided by
    the fixed release: ranges are typed by hand."""
    found = []
    for advisory in published:
        if advisory.get("withdrawn_at"):
            continue
        for item in advisory.get("vulnerabilities") or []:
            package = item.get("package") or {}
            if package.get("ecosystem") != "pip" or normalise(package.get("name") or "") != name:
                continue
            fixed = (item.get("patched_versions") or "").strip()
            ranges = item.get("vulnerable_version_range") or ""
            covered = in_range(version, ranges)
            fixes = [version_key(v) or () for v in re.findall(r"\d+(?:\.\d+)+", fixed)]
            have = version_key(version) or ()
            if covered is None:
                covered = bool(fixes) and max(fixes) > have
            elif not re.search(r"[<=]\s*v?\d", ranges.replace(">=", ">")) and (
                fixes and max(fixes) <= have
            ):
                covered = False  # ranges are often left open («>= 0.8») beside the fix
            if covered:
                found.append(
                    {
                        "package": name,
                        "version": version,
                        "id": advisory["ghsa_id"],
                        "fixed": re.sub(r"[^0-9A-Za-z.,<>=| -]", "", fixed) or NO_FIX,
                        "aliases": [advisory["cve_id"]] if advisory.get("cve_id") else [],
                    }
                )
                break
    return found


def check_project_advisories(
    locked: dict[str, str],
    advisories_of: Callable[[str], list[dict]],
    findings: Findings,
) -> None:
    """Every locked package, direct or not, against its own project's advisories; one that
    pip-audit already reported (by any of its ids) is not repeated."""
    known = {
        (normalise(a["package"]), identifier)
        for a in findings.advisories
        for identifier in [a["id"], *a.get("aliases", [])]
    }
    for name, version in sorted(locked.items()):
        try:
            published = advisories_of(name)
        except (OSError, ValueError, KeyError) as error:
            findings.errors.append(f"advisory lookup for {name} failed: {_why(error)}")
            continue
        for advisory in affecting_advisories(name, version, published):
            ids = {(name, i) for i in [advisory["id"], *advisory["aliases"]]}
            if not ids & known:
                findings.advisories.append(advisory)
                known |= ids


def check_packages(
    direct: set[str],
    locked: dict[str, str],
    releases_of: Callable[[str], list[str]],
    findings: Findings,
    holds: dict[str, Hold] | None = None,
) -> None:
    """Each direct dependency against its releases: the newest in its line, in its major
    and overall (`candidates`). A release a decision holds back is listed as held."""
    holds = holds or {}
    for name in sorted(direct):
        current = locked.get(name)
        if current is None:
            continue
        try:
            releases = releases_of(name)
        except (OSError, ValueError, KeyError) as error:
            findings.errors.append(f"PyPI lookup for {name} failed: {_why(error)}")
            findings.inventory.append(_entry("python", name, current, "", "unknown"))
            continue
        status, newest_listed = "current", ""
        for candidate in candidates(current, releases):
            kind = classify(current, candidate)
            hold = holds.get(name)
            if hold and hold.holds(candidate):
                findings.held.append(
                    {
                        "package": name,
                        "current": current,
                        "newest": candidate,
                        "reason": hold.reason,
                    }
                )
                status = status if status == "update" else "held"
            else:
                findings.packages.append(
                    {"package": name, "current": current, "newest": candidate, "kind": kind}
                )
                status = "update"
            newest_listed = candidate
        findings.inventory.append(_entry("python", name, current, newest_listed, status))


def _entry(kind: str, name: str, current: str, newest: str, status: str) -> dict:
    return {"kind": kind, "name": name, "current": current, "newest": newest, "status": status}


def check_images(pins: list[Pin], registry: Registry, findings: Findings) -> None:
    for pin in pins:
        before = len(findings.images)
        try:
            digest = registry.digest(pin)
            if digest and digest != pin.digest:
                findings.images.append(
                    {
                        "image": pin.reference,
                        "kind": "rebuilt",
                        "detail": f"the tag now points to {digest[:19]}…, pinned {pin.digest[:19]}…",  # noqa: E501
                        "where": ", ".join(pin.where),
                    }
                )
            newer = None
            if VERSION_TAG_RE.match(pin.tag):
                newer = newest_version_tag(pin.tag, registry.tags(pin))
                if newer:
                    findings.images.append(
                        {
                            "image": pin.reference,
                            "kind": "newer tag",
                            "detail": newer,
                            "where": ", ".join(pin.where),
                        }
                    )
        except (OSError, ValueError, KeyError) as error:
            findings.errors.append(f"registry lookup for {pin.reference} failed: {_why(error)}")
            findings.inventory.append(_entry("image", pin.reference, pin.tag, "", "unknown"))
            continue
        changed = len(findings.images) > before
        findings.inventory.append(
            _entry(
                "image",
                pin.reference,
                pin.tag,
                newer or ("rebuilt" if changed else ""),
                "update" if changed else "current",
            )
        )


def check_vendored(
    root: Path,
    files: list[Vendored],
    releases_of: Callable[[str], list[str]],
    findings: Findings,
) -> None:
    """The committed file still has its recorded hash; newer npm releases are listed."""
    for item in files:
        try:
            digest = hashlib.sha256((root / item.path).read_bytes()).hexdigest()
        except OSError as error:
            findings.errors.append(f"vendored {item.name} unreadable: {_why(error)}")
            findings.inventory.append(_entry("vendored", item.name, item.version, "", "unknown"))
            continue
        if digest != item.sha256:
            findings.errors.append(
                f"vendored {item.name} ({item.path}) no longer matches the sha256 recorded in "
                f"{VENDORED.as_posix()}: record the new version and hash with the file"
            )
        try:
            releases = releases_of(item.npm_package)
        except (OSError, ValueError, KeyError) as error:
            findings.errors.append(f"npm lookup for {item.npm_package} failed: {_why(error)}")
            findings.inventory.append(_entry("vendored", item.name, item.version, "", "unknown"))
            continue
        current = version_key(item.version)
        stable = [r for r in releases if VERSION_TAG_RE.match(r) and version_key(r)]
        if current is None or not stable:
            findings.errors.append(f"npm lookup for {item.npm_package} gave no usable release")
            findings.inventory.append(_entry("vendored", item.name, item.version, "", "unknown"))
            continue
        newest = max(stable, key=lambda r: version_key(r) or ())
        same_line = max(
            (r for r in stable if (version_key(r) or ())[:1] == current[:1]),
            key=lambda r: version_key(r) or (),
            default=item.version,
        )
        listed = ""
        for candidate in dict.fromkeys([same_line, newest]):
            kind = classify(item.version, candidate)
            if kind:
                listed = candidate
                findings.vendored.append(
                    {
                        "name": item.name,
                        "path": item.path,
                        "current": item.version,
                        "newest": candidate,
                        "kind": kind,
                    }
                )
        findings.inventory.append(
            _entry("vendored", item.name, item.version, listed, "update" if listed else "current")
        )


def _why(error: Exception) -> str:
    code = getattr(error, "code", None)
    return f"HTTP {code}" if code else type(error).__name__


# -- network -------------------------------------------------------------------


def _open(request: urllib.request.Request) -> Any:
    request.add_header("User-Agent", USER_AGENT)
    return urllib.request.urlopen(request, timeout=TIMEOUT)  # noqa: S310 - fixed https endpoints


def pypi_releases(name: str) -> list[str]:
    """A package's releases on PyPI that still have a file not yanked."""
    request = urllib.request.Request(f"https://pypi.org/pypi/{urllib.parse.quote(name)}/json")
    with _open(request) as response:
        releases = json.load(response)["releases"]
    return [
        version
        for version, files in releases.items()
        if files and not all(item.get("yanked") for item in files)
    ]


class ProjectAdvisories:
    """The advisories a package's own GitHub repository has published (public reads)."""

    def __init__(self, token: str) -> None:
        self._token = token
        self._by_repository: dict[str, list[dict]] = {}

    def __call__(self, name: str) -> list[dict]:
        request = urllib.request.Request(f"https://pypi.org/pypi/{urllib.parse.quote(name)}/json")
        with _open(request) as response:
            info = json.load(response)["info"]
        repository = github_repository(info)
        if repository is None:
            return []  # not on GitHub: pip-audit is what covers it
        if repository not in self._by_repository:
            self._by_repository[repository] = self._published(repository)
        return self._by_repository[repository]

    def _published(self, repository: str) -> list[dict]:
        request = urllib.request.Request(
            f"https://api.github.com/repos/{repository}/security-advisories"
            "?state=published&per_page=100"
        )
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("Authorization", f"Bearer {self._token}")
        try:
            with _open(request) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404:  # the link on PyPI is dead: nothing to ask
                return []
            raise


def github_repository(info: dict) -> str | None:
    """owner/name from a package's PyPI links, the source link before any other."""
    links = {k.lower(): v for k, v in (info.get("project_urls") or {}).items() if v}
    if info.get("home_page"):
        links.setdefault("homepage", info["home_page"])
    ordered = sorted(links.items(), key=lambda kv: not re.search(r"source|repo|code|github", kv[0]))
    for _, url in ordered:
        match = GITHUB_REPOSITORY_RE.match(url)
        if match and match.group(1).lower() not in {"sponsors", "orgs"}:
            return f"{match.group(1)}/{match.group(2)}"
    return None


def npm_releases(name: str) -> list[str]:
    """Published versions of an npm package up to its `latest` dist-tag.

    A version published under another tag (htmx 4.x is `next`) is not a release the
    project calls stable, so it is not offered as an update.
    """
    request = urllib.request.Request(f"https://registry.npmjs.org/{urllib.parse.quote(name)}")
    request.add_header("Accept", "application/vnd.npm.install-v1+json")
    with _open(request) as response:
        document = json.load(response)
    ceiling = version_key(document["dist-tags"]["latest"])
    if ceiling is None:
        raise ValueError("the latest dist-tag is not a plain release")
    return [v for v in document["versions"] if (version_key(v) or ceiling) <= ceiling]


class Registry:
    """Anonymous reads from an OCI registry (Docker Hub, ghcr.io): a tag's digest, its tags."""

    def __init__(self) -> None:
        self._tokens: dict[tuple[str, str], str] = {}

    def _token(self, pin: Pin, challenge: str) -> str:
        key = (pin.registry, pin.repository)
        if key not in self._tokens:
            fields = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
            query = urllib.parse.urlencode(
                {"service": fields.get("service", ""), "scope": f"repository:{pin.repository}:pull"}
            )
            realm = fields.get("realm", "")
            if not realm.startswith("https://"):
                raise ValueError("the registry named no https token service")
            token_url = f"{realm}?{query}"
            with _open(urllib.request.Request(token_url)) as response:  # noqa: S310 - https only
                body = json.load(response)
            self._tokens[key] = body.get("token") or body["access_token"]
        return self._tokens[key]

    def _request(self, pin: Pin, path: str, method: str = "GET") -> Any:
        url = f"https://{pin.registry}/v2/{pin.repository}/{path}"
        headers = {"Accept": MANIFEST_ACCEPT}
        try:
            return _open(urllib.request.Request(url, headers=headers, method=method))
        except urllib.error.HTTPError as error:
            if error.code != 401:
                raise
            challenge = error.headers.get("WWW-Authenticate", "")
        headers["Authorization"] = f"Bearer {self._token(pin, challenge)}"
        return _open(urllib.request.Request(url, headers=headers, method=method))

    def digest(self, pin: Pin) -> str | None:
        with self._request(pin, f"manifests/{pin.tag}", method="HEAD") as response:
            return response.headers.get("Docker-Content-Digest")

    def tags(self, pin: Pin, pages: int = 20) -> list[str]:
        tags: list[str] = []
        path = "tags/list?n=1000"
        for _ in range(pages):
            with self._request(pin, path) as response:
                tags.extend(json.load(response).get("tags") or [])
                link = response.headers.get("Link", "")
            match = re.search(r"<[^>]*/v2/[^>]*/(tags/list\?[^>]*)>", link)
            if not match:
                break
            path = match.group(1)
        return tags


# -- report --------------------------------------------------------------------


def render(findings: Findings, today: dt.date) -> str:
    lines = [f"# {findings.title(today)}", ""]
    lines.append(
        "Report only (docs/adr/0242): nothing here is updated automatically. "
        "A bump is a reviewed pull request like any other change; "
        "images change only in a maintenance window."
    )
    lines.append("")
    lines.append("## Security advisories")
    if findings.advisories:
        lines += ["", "| Package | Locked | Advisory | Fixed in |", "| --- | --- | --- | --- |"]
        lines += [
            f"| {a['package']} | {a['version']} | {a['id']} | {a['fixed']} |"
            for a in findings.advisories
        ]
    else:
        lines += ["", "None known for the locked runtime and development sets."]
    lines += ["", "## Python packages (direct dependencies)"]
    if findings.packages:
        lines += ["", "| Package | Locked | Newest | Kind |", "| --- | --- | --- | --- |"]
        lines += [
            f"| {p['package']} | {p['current']} | {p['newest']} | {p['kind']} |"
            for p in findings.packages
        ]
    else:
        lines += ["", "Every direct dependency is at its newest release."]
    lines += ["", "## Container images"]
    if findings.images:
        lines += ["", "| Image | What | Detail | Pinned in |", "| --- | --- | --- | --- |"]
        lines += [
            f"| {i['image']} | {i['kind']} | {i['detail']} | {i['where']} |"
            for i in findings.images
        ]
    else:
        lines += ["", "Every pinned image is still its tag's current build."]
    lines += ["", "## Vendored browser files"]
    if findings.vendored:
        lines += ["", "| File | Committed | Newest | Kind |", "| --- | --- | --- | --- |"]
        lines += [
            f"| {v['name']} ({v['path']}) | {v['current']} | {v['newest']} | {v['kind']} |"
            for v in findings.vendored
        ]
    else:
        lines += ["", "Every vendored file is its package's newest release."]
    if findings.held:
        lines += ["", "## Held by decision (tools/update_policy.toml)", ""]
        lines += ["| Package | Locked | Released | Why not |", "| --- | --- | --- | --- |"]
        lines += [
            f"| {h['package']} | {h['current']} | {h['newest']} | {h['reason']} |"
            for h in findings.held
        ]
    if findings.assessed:
        lines += [
            "",
            "## Advisories without a fix that do not apply (tools/update_policy.toml)",
            "",
        ]
        lines += ["| Package | Locked | Advisory | Why not |", "| --- | --- | --- | --- |"]
        lines += [
            f"| {a['package']} | {a['version']} | {a['id']} | {a['reason']} |"
            for a in findings.assessed
        ]
    if findings.errors:
        lines += ["", "## Could not check", ""]
        lines += [f"- {error}" for error in findings.errors]
    lines += [
        "",
        "Not covered here: the host's Unraid and Docker Engine "
        "(the monitor's weekly digest names their "
        "versions; Unraid's own update notification says when a new one exists).",
        "",
        f"<!-- update-watch-fingerprint: {findings.fingerprint()} -->",
        f"<!-- update-watch-summary: {findings.summary()} -->",
        f"<!-- update-watch-data: {findings.data(today)} -->",
    ]
    return "\n".join(lines) + "\n"


# -- the rolling issue ---------------------------------------------------------


class GitHub:
    def __init__(self, repository: str, token: str) -> None:
        self.base = f"https://api.github.com/repos/{repository}"
        self.token = token

    def call(self, method: str, path: str, body: dict | None = None) -> object:
        data = json.dumps(body).encode() if body is not None else None
        url = f"{self.base}{path}"
        request = urllib.request.Request(url, data=data, method=method)  # noqa: S310 - fixed https base
        request.add_header("Authorization", f"Bearer {self.token}")
        request.add_header("Accept", "application/vnd.github+json")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        with _open(request) as response:
            return json.load(response)


def publish(github: GitHub, findings: Findings, report: str, today: dt.date) -> str:
    """Create or update the one open `update-watch` issue; comment when the findings changed."""
    open_issues = github.call("GET", f"/issues?labels={LABEL}&state=open&per_page=10")
    if not isinstance(open_issues, list):
        raise TypeError("GitHub did not answer with an issue list")
    title = findings.title(today)
    if not open_issues:
        github.call("POST", "/issues", {"title": title, "body": report, "labels": [LABEL]})
        return "created"
    issue = open_issues[0]
    previous = FINGERPRINT_RE.search(issue.get("body") or "")
    github.call("PATCH", f"/issues/{issue['number']}", {"title": title, "body": report})
    if (previous.group(1) if previous else None) != findings.fingerprint():
        github.call(
            "POST",
            f"/issues/{issue['number']}/comments",
            {"body": f"The findings changed: **{title}**."},
        )
        return "changed"
    return "unchanged"


# -- main ----------------------------------------------------------------------


def collect(
    root: Path,
    audits: list[Path],
    pypi_releases_of: Callable[[str], list[str]] = pypi_releases,
    registry: Registry | None = None,
    releases_of: Callable[[str], list[str]] = npm_releases,
    advisories_of: Callable[[str], list[dict]] | None = None,
) -> Findings:
    findings = Findings()
    for path in audits:
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
            findings.advisories += advisories_from_audit(report)
            findings.errors += unread_by_audit(report)
        except (OSError, ValueError) as error:
            findings.errors.append(f"audit report {path.name} unreadable: {type(error).__name__}")
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    if advisories_of is not None:
        check_project_advisories(locked_versions(lock), advisories_of, findings)
    unique = {(a["package"], a["id"]): a for a in findings.advisories}
    findings.advisories = [
        {k: v for k, v in unique[key].items() if k != "aliases"} for key in sorted(unique)
    ]
    check_packages(
        direct_dependencies(pyproject),
        locked_versions(lock),
        pypi_releases_of,
        findings,
        update_holds(root),
    )
    check_images(image_pins(root), registry or Registry(), findings)
    check_vendored(root, vendored_files(root), releases_of, findings)
    reasons = assessed_advisories(root)
    for advisory in list(findings.advisories):
        reason = reasons.get((normalise(advisory["package"]), advisory["id"]))
        if reason and advisory["fixed"] == NO_FIX:
            findings.advisories.remove(advisory)
            findings.assessed.append(advisory | {"reason": reason})
    advised = {normalise(a["package"]) for a in findings.advisories}
    for entry in findings.inventory:
        if entry["kind"] == "python" and entry["name"] in advised:
            entry["status"] = "advisory"
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument(
        "--audit", type=Path, action="append", default=[], help="a pip-audit JSON report"
    )
    parser.add_argument(
        "--summary", type=Path, help="append the Markdown report here (GITHUB_STEP_SUMMARY)"
    )
    parser.add_argument("--json", type=Path, help="write the findings as JSON here")
    parser.add_argument(
        "--publish-issue", action="store_true", help="create/update the rolling GitHub issue"
    )
    parser.add_argument(
        "--project-advisories",
        action="store_true",
        help="ask each package's own GitHub project for its advisories (needs GITHUB_TOKEN)",
    )
    arguments = parser.parse_args(argv)

    today = dt.datetime.now(dt.UTC).date()
    projects = (
        ProjectAdvisories(os.environ["GITHUB_TOKEN"]) if arguments.project_advisories else None
    )
    findings = collect(arguments.root, arguments.audit, advisories_of=projects)
    report = render(findings, today)
    print(report)
    if arguments.summary:
        with arguments.summary.open("a", encoding="utf-8") as summary:
            summary.write(report)
    if arguments.json:
        arguments.json.write_text(json.dumps(findings.__dict__, indent=2), encoding="utf-8")
    if arguments.publish_issue:
        outcome = publish(
            GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]),
            findings,
            report,
            today,
        )
        print(f"issue: {outcome}")
    # Visible, not silent: a check that could not run is not «nothing new».
    for error in findings.errors:
        print(f"::error title=Update watch could not check::{error}")
    if findings.advisories:
        print(f"{len(findings.advisories)} security advisories are open.", file=sys.stderr)
        return 1
    if findings.errors:
        print(f"{len(findings.errors)} checks could not run.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
