"""The virus scanner itself, behind one small interface (docs/adr/0270).

A backend answers two questions: what are you, and what do you say about these
bytes. Another scanner (the hosting partner's own, for one) is one more class in
:data:`BACKENDS` and a value of ``MALWARE_SCANNER_BACKEND``; the worker, the lock
and the Haldus page do not change.

Three answers, never two: clean, found, and *could not be checked*. A scan that
stopped at a limit, met a password or ended in an error says nothing about the
file, so it is never reported as clean. A scanner that cannot be reached has not
answered at all: :class:`ScannerUnavailable`, and nothing is recorded.
"""

from __future__ import annotations

import datetime as dt
import re
import socket
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

from django.conf import settings

CLEAN = "CLEAN"
FOUND = "FOUND"
UNCHECKED = "UNCHECKED"

#: ClamAV's own names for «I stopped before the end» and «I could not open this»,
#: reported in the same shape as a virus (`AlertExceedsMax`, `AlertEncrypted`).
_NOT_A_VIRUS = ("Heuristics.Limits.Exceeded", "Heuristics.Encrypted")


class ScannerUnavailable(RuntimeError):
    """Nobody answered. Says nothing about any file."""


class ScanInterrupted(RuntimeError):
    """The scanner took this file and then broke off. Asked again, but not for ever."""


@dataclass(frozen=True)
class Verdict:
    state: str
    detail: str = ""


@dataclass(frozen=True)
class Engine:
    name: str
    signatures_at: dt.datetime | None = None


class Backend(Protocol):
    def engine(self) -> Engine: ...

    def scan(self, chunks: Iterable[bytes]) -> Verdict: ...


def interpret(reply: str) -> Verdict:
    """One clamd stream reply. An answer we do not recognise is not «clean»."""
    text = reply.strip("\x00 \r\n")
    body = text.removeprefix("stream:").strip()
    if body.endswith(" FOUND"):
        name = body[: -len(" FOUND")].strip()
        state = UNCHECKED if name.startswith(_NOT_A_VIRUS) else FOUND
        return Verdict(state, name[:200])
    if text == "stream: OK":
        return Verdict(CLEAN)
    return Verdict(UNCHECKED, body[:200] or "no answer")


class ClamAV:
    """clamd over its own TCP protocol. The bytes are streamed; it mounts none of ours."""

    #: How long to wait for the connection, and for PING/VERSION.
    CONNECT_SECONDS = 10.0

    def _connect(self) -> socket.socket:
        address = (settings.MALWARE_SCANNER_HOST, settings.MALWARE_SCANNER_PORT)
        try:
            return socket.create_connection(address, timeout=self.CONNECT_SECONDS)
        except OSError as error:
            raise ScannerUnavailable(f"clamd: {error}") from error

    @staticmethod
    def _reply(sock: socket.socket) -> str:
        reply = bytearray()
        while b"\x00" not in reply and len(reply) < 8192:
            received = sock.recv(4096)
            if not received:
                break
            reply.extend(received)
        return reply.decode("utf-8", "replace").strip("\x00 \r\n")

    def engine(self) -> Engine:
        """`ClamAV 1.5.5/28220/Wed Dec 23 06:28:08 2026`, or unavailable.

        Without a signature number clamd has no database loaded and would call
        everything clean, so that counts as not answering.
        """
        with self._connect() as sock:
            try:
                sock.sendall(b"zVERSION\x00")
                reply = self._reply(sock)
            except OSError as error:
                raise ScannerUnavailable(f"clamd: {error}") from error
        found = re.fullmatch(r"(ClamAV [^/]+)/(\d+)/(.+)", reply)
        if found is None:
            raise ScannerUnavailable(f"clamd has no signature database: {reply[:80]!r}")
        try:
            made = dt.datetime.strptime(found[3], "%a %b %d %H:%M:%S %Y").replace(tzinfo=dt.UTC)
        except ValueError:
            made = None
        return Engine(f"{found[1]}/{found[2]}"[:120], made)

    def scan(self, chunks: Iterable[bytes]) -> Verdict:
        with self._connect() as sock:
            sock.settimeout(settings.MALWARE_SCANNER_TIMEOUT_SECONDS)
            try:
                sock.sendall(b"zINSTREAM\x00")
                for chunk in chunks:
                    if chunk:
                        sock.sendall(len(chunk).to_bytes(4, "big") + chunk)
                sock.sendall((0).to_bytes(4, "big"))
                reply = self._reply(sock)
            except OSError as error:
                raise ScanInterrupted(f"clamd: {error}") from error
        if not reply:
            raise ScanInterrupted("clamd closed the connection without an answer")
        return interpret(reply)


BACKENDS: dict[str, type[Backend]] = {"clamav": ClamAV}


def configured() -> bool:
    """Whether this deployment has a scanner at all (``none`` is the default)."""
    return settings.MALWARE_SCANNER_BACKEND in BACKENDS


def backend() -> Backend:
    if not configured():
        raise ScannerUnavailable("MALWARE_SCANNER_BACKEND names no scanner")
    return BACKENDS[settings.MALWARE_SCANNER_BACKEND]()
