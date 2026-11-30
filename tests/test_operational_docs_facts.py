"""Operational documents state what production is, not what it was (audit r99, PK-08).

The r99 audit found runbooks and decision records that were accurate the day
they were written and then kept reading as current: backups described as
unscheduled after a daily schedule had been installed, ADRs calling themselves
inactive after the release that activated them, a Compose drift described as
open after the maintenance that removed it, a 41-minute Appdata Backup stop
measured in August quoted beside a 26-second one measured in November.

Each test names a sentence that was found stale (finding ID in the docstring)
and, where a fact replaced it, that the fact is there. They read Markdown only;
nothing here needs a database. They check wording, not policy: none of them
decides whether the Appdata Backup plugin should keep stopping Juristid.
"""

from __future__ import annotations

from pathlib import Path

from django.conf import settings

ROOT = Path(settings.BASE_DIR)
ADR = ROOT / "docs" / "adr"
UNRAID = ROOT / "deploy" / "unraid-main"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _adr(number: str) -> str:
    (path,) = sorted(ADR.glob(f"{number}-*.md"))
    return _read(path)


def _status_block(text: str) -> str:
    """The `Date: … · Status: …` paragraph at the top of an ADR."""
    start = text.index("Status:")
    end = text.find("\n\n", start)
    return text[start : end if end != -1 else None]


def _flat(text: str) -> str:
    """Line breaks inside a paragraph are not part of a sentence."""
    return " ".join(text.split())


# ---------------------------------------------------------------------------
# INTA-12, INTB-13: decision records
# ---------------------------------------------------------------------------


def test_deployed_parity_and_processing_adrs_do_not_call_themselves_inactive() -> None:
    """INTA-12: ADR 0238 and 0239 said «Not active in production» after release
    98 deployed them on 29.11.2026."""
    for number in ("0238", "0239"):
        status = _flat(_status_block(_adr(number)))
        assert "Not active in production" not in status, f"ADR {number} status is stale"
        assert "release 98" in status, f"ADR {number} status no longer names its release"


def test_the_mcp_adr_states_the_writer_roles_real_reach() -> None:
    """INTB-13: the writer role can insert a pending proposal naming any person
    whose live token family it can read, not only «for tokens it holds». The
    person's own approval on Juristid's page still stands between that row and
    any business write."""
    text = _flat(_adr("0234"))
    assert "for tokens it holds" not in text
    assert "any person whose live token family" in text
    assert "approve" in text.split("## Remaining gaps", 1)[1].split("## Reversibility", 1)[0]


# ---------------------------------------------------------------------------
# OPS-12: the nightly cycle and the backup schedule
# ---------------------------------------------------------------------------


def test_the_cycle_adr_does_not_promise_to_end_before_the_dumps() -> None:
    """OPS-12: ADR 0229 §9 said the cycle «normally ends ≈ 21:20 / 22:20 UTC,
    before the 23:00 dumps». The lanes start at 01:00 Tallinn, so the first
    winter nights ended 23:14–23:15 UTC, overlapping the 23:00 host dump."""
    text = _flat(_adr("0229"))
    assert "before the 23:00 dumps" not in text
    assert "23:14" in text


def test_the_recovery_runbook_names_the_installed_backup_schedule() -> None:
    """OPS-12: RECOVERY.md said «nothing is scheduled today» and «nothing
    schedules the backup at all» while `45 20 * * *` had run on the host since
    04.11.2026."""
    text = _flat(_read(UNRAID / "RECOVERY.md"))
    assert "nothing is scheduled today" not in text
    assert "nothing schedules the backup at all" not in text
    assert "whenever somebody runs it" not in text
    assert "`45 20 * * *`" in text
    assert "04.11.2026" in text


# ---------------------------------------------------------------------------
# OPS-12 (backup-interference findings of 30.11.2026): Unraid Appdata Backup
# ---------------------------------------------------------------------------


def test_the_appdata_backup_stop_is_quoted_as_measured_on_30_11() -> None:
    """The 41-minute stop was the 31.08.2026 measurement. On 30.11.2026 the
    plugin stopped the database for 26 s and web for 76 s. Neither document may
    present 41 minutes as the current cost."""
    recovery = _flat(_read(UNRAID / "RECOVERY.md"))
    register = _flat(_read(ROOT / "docs" / "open-decisions.md"))
    for name, text in (("RECOVERY.md", recovery), ("open-decisions.md", register)):
        assert "about 41 minutes every Monday" not in text, name
        assert "26 s" in text and "76 s" in text, f"{name} lacks the 30.11 measurement"


def test_the_appdata_backup_window_is_not_shifted_by_an_hour() -> None:
    """Cron `00 01 * * 1` on a UTC host is 03:00 in Tallinn in winter; the old
    text said 04:00–04:45, and the plugin's own log printed 03:00:01 on 30.11."""
    for path in (UNRAID / "RECOVERY.md", ROOT / "docs" / "open-decisions.md"):
        text = _flat(_read(path))
        assert "04:00–04:45" not in text, path.name


def test_no_document_says_the_appdata_backup_copies_the_environment_files() -> None:
    """The plugin never archived `config/*.env` (no container mounts `config/`);
    its only Juristid secret is the tunnel credential. Only the nightly USB
    snapshot copies `config/`."""
    register = _flat(_read(ROOT / "docs" / "open-decisions.md"))
    assert "the only thing copying some configuration and credential state" not in register
    incident = _flat(_read(ROOT / "docs" / "incident-response.md"))
    assert "snapshot of `config/` and the weekly Appdata Backup tar" not in incident
    recovery = _flat(_read(UNRAID / "RECOVERY.md"))
    assert "never `config/*.env`" in recovery


def test_the_appdata_backup_change_is_recorded_as_pending_not_made() -> None:
    """The recommendation to skip the five Juristid containers is an owner
    decision. The runbook records it as recommended and not applied."""
    recovery = _flat(_read(UNRAID / "RECOVERY.md"))
    assert "skip: yes" in recovery
    assert "not applied" in recovery


# ---------------------------------------------------------------------------
# OPS-12: the ENG-071 Compose drift was removed on 20.11.2026
# ---------------------------------------------------------------------------


def test_the_release_runbooks_do_not_describe_the_eng071_drift_as_current() -> None:
    """README and OPERATOR said the running `db` and `tunnel` «have not matched»
    `compose.yml` since ENG-071. The 20.11.2026 maintenance recreated both; the
    dry-run gate stays, because a rollback to r80 or earlier brings it back."""
    readme = _flat(_read(UNRAID / "README.md"))
    operator = _flat(_read(UNRAID / "OPERATOR.md"))
    assert "their running containers have not matched `compose.yml`" not in readme
    assert "But theirs has changed" not in operator
    for name, text in (("README.md", readme), ("OPERATOR.md", operator)):
        assert "20.11.2026" in text, f"{name} does not date the end of the drift"
    assert "up -d --no-build --dry-run" in readme, "the dry-run gate itself must stay"
