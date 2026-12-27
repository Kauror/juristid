"""The suite's settings are the same whatever the developer's shell exports."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_PROGRAM = """
import json, os
from config import test_settings as s
print(json.dumps({
    "DEBUG": s.DEBUG,
    "AUTH_MODE": s.AUTH_MODE,
    "SHARED_GATE_MAX_ATTEMPTS": s.SHARED_GATE_MAX_ATTEMPTS,
    "MCP_ENABLED": s.MCP_ENABLED,
    "RIIGIKOGU_MONITORING": s.RIIGIKOGU_MONITORING,
    "PENDING_UPLOAD_GRACE_HOURS": s.PENDING_UPLOAD_GRACE_HOURS,
    "database": s.DATABASES["default"]["NAME"],
    "environment": {name: os.environ.get(name) for name in ("AUTH_MODE", "MCP_ENABLED")},
}))
"""

#: Values no deployment uses together, so a leak of any one shows.
EXPORTED = {
    "DJANGO_DEBUG": "1",
    "AUTH_MODE": "shared_gate",
    "SHARED_GATE_MAX_ATTEMPTS": "99",
    "MCP_ENABLED": "1",
    "JURISTID_RIIGIKOGU_MONITORING": "1",
    "PENDING_UPLOAD_GRACE_HOURS": "99",
}


def _settings_with(**exported: str) -> dict[str, object]:
    environment = {name: value for name, value in os.environ.items() if name not in EXPORTED}
    environment.pop("DATABASE_URL", None)
    result = subprocess.run(  # noqa: S603 - this interpreter and the repository's settings
        [sys.executable, "-c", _PROGRAM],
        cwd=ROOT,
        env={**environment, "POSTGRES_DB": "nimetatud_baas", **exported},
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_exported_settings_do_not_reach_the_suite():
    plain, exported = _settings_with(), _settings_with(**EXPORTED)

    # The process keeps its environment: a child it starts on the real settings reads it.
    assert exported.pop("environment") == {"AUTH_MODE": "shared_gate", "MCP_ENABLED": "1"}
    plain.pop("environment")
    assert exported == plain
    # Which database to use is still the shell's to say.
    assert plain["database"] == "nimetatud_baas"
