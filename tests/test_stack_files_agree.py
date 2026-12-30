"""Small promises of the stack's files that nothing else holds."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from django.conf import settings

ROOT = Path(settings.BASE_DIR)


def _text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_the_practice_copy_answers_this_computer_only():
    services = yaml.safe_load(_text("docker-compose.yml"))["services"]
    ports = [port for service in services.values() for port in service.get("ports", [])]
    assert len(ports) == 2 and all(port.startswith("127.0.0.1:") for port in ports)


def test_web_has_time_to_finish_what_is_under_way():
    web = yaml.safe_load(_text("deploy/unraid-main/compose.yml"))["services"]["web"]
    # gunicorn's own patience is 30 s; the container must not be killed before it.
    assert int(web["stop_grace_period"].removesuffix("s")) > 30


def test_the_database_has_time_to_write_everything_out():
    db = yaml.safe_load(_text("deploy/unraid-main/compose.yml"))["services"]["db"]
    assert int(db["stop_grace_period"].removesuffix("s")) >= 60


def test_the_kit_writes_its_journal_as_soon_as_a_migration_is_applied():
    script = _text("ops/kit/d2-migrate.sh")
    loop = script[script.index('while [ "$#" -gt 0 ]') :]
    loop = loop[: loop.index("\ndone")]
    assert loop.index("kit_state_mark d2-migrated") < loop.index("failed rc=")


def test_the_lock_check_knows_the_kits_own_migration_script():
    pattern = re.search(r"^PATTERN='(.+)'$", _text("ops/kit/host-lock-check.sh"), re.M)
    assert pattern and re.search(pattern[1], "bash /srv/release/d2-migrate.sh documents 0018")


def test_the_role_statements_are_never_piped_straight_into_the_database():
    guides = ("docs/mcp/OPERATIONS.md", "deploy/unraid-main/RECOVERY.md")
    for line in "\n".join(_text(guide) for guide in guides).splitlines():
        assert not ("--print-sql" in line and "| docker exec -i juristid-main-db psql" in line)


def test_both_guides_write_the_mode_list_the_undo_loop_reads():
    for guide in ("BACKUP-REMEDIATION.md", "RECOVERY.md"):
        written = re.findall(
            r"-printf '([^']+)' > \"\$L/confidentiality-modes", _text(f"deploy/unraid-main/{guide}")
        )
        assert written == [r"%m\t%p\0"], guide
