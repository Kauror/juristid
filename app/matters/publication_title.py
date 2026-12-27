"""The page title of a koda.ee publication, read before the record is saved.

`+ Ülevaade / uudis` previews what the pasted address is before `Lisa ülevaade
/ uudis` is pressed: its kind (`publication_kind`) and its title. This module is
the title half, and the **one** place this application contacts an address a
person pasted (docs/adr/0089 §4, amended 2026-10-07).

**Only the Chamber's own site, and only like this.** The fence is the host, not
the content:

- `https` only — an `http://` koda.ee address is read over `https`;
- the host is `koda.ee` or `www.koda.ee` and nothing else — no port, no
  userinfo, no other domain — so nobody can point the server at an internal
  address, a metadata endpoint or a third-party site;
- every redirect is followed by hand and must pass the same test (koda.ee
  sends `koda.ee/…` to `www.koda.ee/…`); at most three;
- a short timeout and a size cap; nothing is stored, logged or followed from
  the page itself.

What it reads is `og:title`, or `<title>` without the site's own
«| Eesti Kaubandus-Tööstuskoda». Any failure is an empty answer: the preview
then says nothing and the person types the title, as before.

`settings.PUBLICATION_TITLE_FETCH` switches it off where no network is wanted
(the test suite, CI, a recovery rehearsal).
"""

from __future__ import annotations

import codecs
import html
import http.client
import re
import urllib.error
import urllib.request
from html.parser import HTMLParser
from time import monotonic
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

from django.conf import settings

from app.core import outbound
from app.matters.publication_kind import KODA_HOSTS

#: Seconds for each request; the preview is a convenience, never a wait.
TIMEOUT_SECONDS = 4
#: Seconds for the whole fetch, redirects and reading included. The timeout
#: above bounds each socket operation, so a page trickling a byte at a time
#: would otherwise hold the preview for as long as it liked (AUD-052 DX-8).
TOTAL_SECONDS = 8
#: A koda.ee article is ~90 KB; the title is in the first few.
MAX_BYTES = 512 * 1024
#: How much one read asks for; the total deadline is checked between reads.
CHUNK_BYTES = 16 * 1024
MAX_REDIRECTS = 3
SITE_SUFFIX = re.compile(r"\s*[|–-]\s*Eesti Kaubandus-Tööstuskoda\s*$")
USER_AGENT = "Juristid (Eesti Kaubandus-Tööstuskoda; pealkirja eelvaade)"
NEWS_AGENT = "Juristid (Eesti Kaubandus-Tööstuskoda; uudiste kontroll)"


def fetchable_url(url: str | None) -> str:
    """The `https` form of a koda.ee address, or ``""`` for anything else."""
    if not url:
        return ""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https"):
        return ""
    if parts.username or parts.password or port not in (None, 443):
        return ""
    host = (parts.hostname or "").lower()
    if host not in KODA_HOSTS:
        return ""
    return urlunsplit(("https", host, parts.path or "/", parts.query, ""))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Hand every redirect back, so `_fetch` can check where it points."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class _TitleReader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.og_title = ""
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "meta":
            named = dict(attrs)
            if (named.get("property") or "").lower() == "og:title" and not self.og_title:
                self.og_title = named.get("content") or ""
        elif tag == "title" and not self.title:
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data


def _clean(text: str) -> str:
    text = " ".join(html.unescape(text or "").split())
    return SITE_SUFFIX.sub("", text).strip()


def title_from_html(body: str) -> str:
    """`og:title`, else `<title>` without the site's name; ``""`` if neither."""
    reader = _TitleReader()
    try:
        reader.feed(body)
    except Exception:
        return ""
    return _clean(reader.og_title) or _clean(reader.title)


def _charset(declared: str | None) -> str:
    """The page's declared encoding if Python knows it, else UTF-8 (AUD-052 DX-8)."""
    try:
        return codecs.lookup(declared or "utf-8").name
    except LookupError:
        return "utf-8"


def _read(response: Any, deadline: float, max_bytes: int = MAX_BYTES) -> bytes | None:
    """Up to ``max_bytes``, in chunks; ``None`` once the total deadline has passed.

    `read1` returns what one socket read brings, so each step is bounded by
    `TIMEOUT_SECONDS`; `read(n)` would keep reading until it had all n bytes.
    """
    read = getattr(response, "read1", response.read)
    chunks: list[bytes] = []
    size = 0
    while size < max_bytes:
        if monotonic() > deadline:
            return None
        chunk = read(min(CHUNK_BYTES, max_bytes - size))
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    return b"".join(chunks)


def _fetch(
    url: str,
    *,
    max_bytes: int = MAX_BYTES,
    seconds: float = TOTAL_SECONDS,
    timeout: float = TIMEOUT_SECONDS,
    agent: str = USER_AGENT,
    accept: str = "text/html",
) -> str:
    deadline = monotonic() + seconds
    for _hop in range(MAX_REDIRECTS + 1):
        # Every address here came through `fetchable_url`: `https`, koda.ee.
        if not url.startswith("https://"):
            return ""
        remaining = deadline - monotonic()
        if remaining <= 0:
            return ""
        request = urllib.request.Request(  # noqa: S310 — https and koda.ee only, checked above
            url, headers={"User-Agent": agent, "Accept": accept}
        )
        try:
            with _OPENER.open(request, timeout=min(timeout, remaining)) as response:
                raw = _read(response, deadline, max_bytes)
                if raw is None:
                    return ""
                charset = _charset(response.headers.get_content_charset())
                return raw.decode(charset, errors="replace")
        except urllib.error.HTTPError as error:
            if error.code not in (301, 302, 303, 307, 308):
                return ""
            url = fetchable_url(urljoin(url, error.headers.get("Location") or ""))
            if not url:
                return ""
    return ""


def read_koda_page(url: str, *, max_bytes: int = MAX_BYTES, seconds: float = 30) -> str:
    """A koda.ee page for the nightly news check (`app.ai_helpers.news_watch`), behind the
    same fence as the title; ``""`` for any failure. The caller owns its own switch."""
    target = fetchable_url(url)
    if not target or outbound.is_closed():
        return ""
    try:
        return _fetch(
            target,
            max_bytes=max_bytes,
            seconds=seconds,
            timeout=15,
            agent=NEWS_AGENT,
            accept="text/html, application/xml",
        )
    except (OSError, ValueError, LookupError, http.client.HTTPException):
        return ""


def fetch_publication_title(url: str | None) -> str:
    """The koda.ee page's title, or ``""`` — never an exception."""
    if not getattr(settings, "PUBLICATION_TITLE_FETCH", False) or outbound.is_closed():
        return ""
    target = fetchable_url(url)
    if not target:
        return ""
    try:
        body = _fetch(target)
    # Named rather than `Exception`: a socket or TLS failure (OSError), a bad
    # address or decode (ValueError), an unknown codec (LookupError) and a
    # malformed or truncated response — `BadStatusLine`, `IncompleteRead`,
    # `LineTooLong` — which `http.client` raises outside OSError (AUD-052 DX-8).
    except (OSError, ValueError, LookupError, http.client.HTTPException):
        return ""
    return title_from_html(body)
