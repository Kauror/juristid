"""Which page a comment was left on: its route, its family, and the Teema it belongs to.

The browser sends the address; the server resolves it against the URL
configuration, so the page type is the route that draws the page and cannot be
made up. Every Teema tab (``matters:matter_*`` with a Teema id) is one family,
«Teema leht», so ten comments on ten Teemad land in one group; a page that
exists once (a Statistika tab, Minu asjad, a Haldus page) is its own family
(the owner, 18.12.2026).
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from django.urls import Resolver404, resolve

#: Families of shared pages, and how Haldus names them.
TEEMA = "teema"
FAMILY_LABELS = {TEEMA: "Teema leht"}

#: Pages that never get the button and are never a comment's page.
EXCLUDED_PREFIXES = ("/admin/", "/static/", "/media/", "/healthz")


@dataclass(frozen=True)
class PageRef:
    path: str
    page_type: str
    page_family: str
    matter_id: str | None


def clean_path(raw: str) -> str | None:
    """A local path with its query, or None. Never a host, scheme or fragment."""
    raw = (raw or "").strip()
    if not raw.startswith("/") or raw.startswith("//") or "\\" in raw:
        return None
    parts = urlsplit(raw)
    if parts.scheme or parts.netloc:
        return None
    path = parts.path or "/"
    if any(path.startswith(prefix) for prefix in EXCLUDED_PREFIXES):
        return None
    return f"{path}?{parts.query}" if parts.query else path


def path_only(path: str) -> str:
    return path.split("?", 1)[0]


def page_for(raw_path: str) -> PageRef | None:
    """Resolve an address to its page, or None when no page of Juristid lives there."""
    path = clean_path(raw_path)
    if path is None:
        return None
    try:
        match = resolve(path_only(path))
    except Resolver404:
        return None
    route = match.view_name or ""
    if not route:
        return None
    family = route
    matter_id: str | None = None
    if match.namespace == "matters" and "pk" in match.kwargs:
        if (match.url_name or "").startswith("matter_"):
            family = TEEMA
            matter_id = str(match.kwargs["pk"])
    return PageRef(path=path, page_type=route[:100], page_family=family[:100], matter_id=matter_id)


def family_label(family: str, fallback: str = "") -> str:
    return FAMILY_LABELS.get(family) or fallback or family
