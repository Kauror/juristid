"""LimeSurvey response counts for a `Kaasamine`'s questionnaire (docs/adr/0246).

A lawyer pastes the questionnaire's address in `Küsimustiku link`; this reads the
number of responses back from koda's LimeSurvey and keeps it beside the round,
as «N vastust, seisuga …». Three rules keep it small and safe:

* **A stats-only user, from the host's environment.** The credentials are the
  host secrets `JURISTID_LIMESURVEY_USER` and `JURISTID_LIMESURVEY_PASSWORD`,
  never in the repository, the database or a log. Unset means the feature is
  off: nothing is requested.
* **Only koda's own LimeSurvey.** The host must be on `LIMESURVEY_HOSTS`
  (default `koda.limesurvey.net`); the one number sent out is the survey id.
  No Teema text, title or person leaves the application.
* **Counts only, kept apart from the lawyer's own `Vastuseid`.** The figure is
  stored in `EngagementSurveyStat` with the time it was read; it never
  overwrites what a person wrote, and a failed read keeps the last good count
  and says it failed.

The interface is LimeSurvey's RemoteControl 2 (JSON-RPC): `get_session_key`,
`get_summary`, `release_session_key`. It must be switched on in LimeSurvey's
global settings, and the user needs statistics rights on the survey.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlsplit

from django.conf import settings

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 20
MAX_BYTES = 1024 * 1024
RPC_PATH = "/index.php/admin/remotecontrol"
_ID = re.compile(r"^/(?:index\.php/)?(\d{4,9})(?:/|$)")
_PATH_SID = re.compile(r"/sid/(\d{4,9})(?:/|$)")


class SurveyError(Exception):
    """A read that did not work; the message is safe to show and never holds a secret."""


@dataclass(frozen=True)
class Counts:
    completed: int
    incomplete: int


def hosts() -> frozenset[str]:
    return frozenset(
        str(h).casefold() for h in getattr(settings, "LIMESURVEY_HOSTS", ("koda.limesurvey.net",))
    )


def configured() -> bool:
    return bool(
        getattr(settings, "LIMESURVEY_USER", "") and getattr(settings, "LIMESURVEY_PASSWORD", "")
    )


def survey_ref(url: str) -> tuple[str, int] | None:
    """``(host, survey id)`` from a questionnaire address, or ``None``.

    Reads `https://koda.limesurvey.net/383166?newtest=Y`, `…/index.php/383166` and
    `…/index.php/survey/index/sid/383166`. A host that is not koda's LimeSurvey is
    refused here, so nothing else is ever contacted.
    """
    try:
        parts = urlsplit((url or "").strip())
    except ValueError:
        return None
    host = (parts.hostname or "").casefold()
    if parts.scheme != "https" or host not in hosts() or parts.username or parts.password:
        return None
    match = _ID.match(parts.path) or _PATH_SID.search(parts.path)
    if match:
        return host, int(match.group(1))
    sid = parse_qs(parts.query).get("sid", [""])[0]
    return (host, int(sid)) if sid.isdigit() and 4 <= len(sid) <= 9 else None


def _call(host: str, method: str, params: list[Any]) -> Any:
    body = json.dumps({"method": method, "params": params, "id": 1}).encode()
    request = urllib.request.Request(
        f"https://{host}{RPC_PATH}",
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as answer:  # noqa: S310
            raw = answer.read(MAX_BYTES + 1)
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise SurveyError("LimeSurvey ei vastanud") from error
    if len(raw) > MAX_BYTES:
        raise SurveyError("LimeSurvey vastus oli liiga suur")
    try:
        answer_json = json.loads(raw)
    except ValueError as error:
        raise SurveyError("LimeSurvey vastus ei olnud loetav") from error
    if not isinstance(answer_json, dict) or answer_json.get("error"):
        raise SurveyError("LimeSurvey keeldus päringust")
    return answer_json.get("result")


def _count(value: Any) -> int:
    try:
        number = int(str(value))
    except ValueError as error:
        raise SurveyError("LimeSurvey vastuses ei olnud arvu") from error
    if number < 0:
        raise SurveyError("LimeSurvey vastuses ei olnud arvu")
    return number


def fetch(host: str, survey_id: int, *, call: Any = None) -> Counts:
    """The survey's response counts. One session, always released.

    ``call`` is the transport (``(host, method, params) -> result``); tests give
    their own so no network is touched.
    """
    call = call or _call
    user = getattr(settings, "LIMESURVEY_USER", "")
    password = getattr(settings, "LIMESURVEY_PASSWORD", "")
    if not (user and password):
        raise SurveyError("LimeSurvey ühendus ei ole seadistatud")
    key = call(host, "get_session_key", [user, password])
    if not isinstance(key, str) or not key:
        # LimeSurvey answers a failed sign-in with a status object, not a key.
        raise SurveyError("LimeSurvey ei lubanud sisse")
    try:
        completed = call(host, "get_summary", [key, survey_id, "completed_responses"])
        incomplete = call(host, "get_summary", [key, survey_id, "incomplete_responses"])
        return Counts(_count(completed), _count(incomplete))
    finally:
        try:
            call(host, "release_session_key", [key])
        except SurveyError:
            logger.info("limesurvey: session key was not released")
