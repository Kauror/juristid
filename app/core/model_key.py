"""The existing Claude key, read where the process has none in its environment.

The nightly jobs get ``ANTHROPIC_API_KEY`` in their environment. The web container
has none there; the deployment mounts the key's file read-only and names it in
``JURISTID_STATS_CHAT_KEY_FILE`` (docs/adr/0260 §4). «Küsi» and «Käivita kohe»
(docs/adr/0255, amendment 24.12.2026) both read it here.
"""

from __future__ import annotations

import os
from pathlib import Path

from django.conf import settings

KEY_NAME = "ANTHROPIC_API_KEY"


def key_from_text(text: str) -> str:
    """The key in a key file: its ``ANTHROPIC_API_KEY=`` line, else the file's one bare line.

    Nothing else in a KEY=VALUE file is read or kept, so a file that also holds other
    settings gives the caller the key and only the key.
    """
    bare: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        if sep:
            if name.strip().removeprefix("export ").strip() == KEY_NAME:
                return value.strip().strip('"').strip("'")
            continue
        bare.append(line)
    return bare[0] if len(bare) == 1 else ""


def model_key() -> str:
    """The key, or "" when absent. Read on each use, so a key changed in the file is
    used without a restart."""
    path = str(getattr(settings, "STATS_CHAT_KEY_FILE", "") or "")
    if not path:
        return os.environ.get(KEY_NAME, "")
    try:
        return key_from_text(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return ""
