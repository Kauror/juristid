"""A class the week and statistics styles name is a class some page draws."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STYLES = ROOT / "static" / "css" / "week-overview.css"


def test_every_class_in_the_week_styles_is_drawn_somewhere():
    rules = re.sub(r"/\*.*?\*/", "", STYLES.read_text(encoding="utf-8"), flags=re.S)
    named = set(re.findall(r"\.([A-Za-z_][\w-]*)", rules))
    assert named
    drawn: set[str] = set()
    for folder, pattern in (("templates", "*.html"), ("app", "*.py"), ("static/js", "*.js")):
        for path in (ROOT / folder).rglob(pattern):
            drawn |= set(re.findall(r"[A-Za-z_][\w-]*", path.read_text(encoding="utf-8")))
    assert named - drawn == set()
