"""Leaving, listing and closing page comments (docs/adr/0263).

Views, the export command and the MCP readers all go through here, so the
rules on what a comment holds and who sees which comments live in one place.
"""

from __future__ import annotations

import base64
import binascii
import logging
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from django.db import connection, transaction
from django.db.models import Max, Q, QuerySet
from django.utils import timezone

from app.feedback import models as m
from app.feedback import pages
from app.feedback.models import FeedbackStatus, PageComment
from app.matters.deletion import TOMBSTONE_TITLE

logger = logging.getLogger(__name__)

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
DATA_URL_PREFIX = "data:image/png;base64,"
#: The owner's limit against a runaway script: comments per person per hour.
HOURLY_LIMIT = 60
#: A screenshot is cleared this long after its comment was closed; the text stays.
SCREENSHOT_KEEP_DAYS = 180
#: Fields of `client` kept, each cut short.
CLIENT_KEYS = (
    "viewport",
    "screen",
    "theme",
    "text_size",
    "user_agent",
    "scroll",
    "release",
    "spot",
)
#: What a comment quotes of the page it was left on, and what was answered to it.
TEXT_ABOUT_THE_PAGE = (
    "page_title",
    "element_text",
    "context_heading",
    "selected_text",
    "selection_before",
    "selection_after",
    "resolution_note",
)


class Refused(Exception):
    """A comment that cannot be saved; the message is safe to show."""


def _cut(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


def decode_screenshot(raw: str | None) -> bytes | None:
    """A PNG data URL from the browser, or None. Anything else is dropped, not refused."""
    if not raw or not raw.startswith(DATA_URL_PREFIX):
        return None
    encoded = raw[len(DATA_URL_PREFIX) :]
    if len(encoded) > m.SCREENSHOT_MAX_BYTES * 4 // 3 + 4:
        return None
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        return None
    if not data.startswith(PNG_SIGNATURE) or len(data) > m.SCREENSHOT_MAX_BYTES:
        return None
    return data


def _client(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    return {key: _cut(raw.get(key), 300) for key in CLIENT_KEYS if raw.get(key)}


def crop_style(client: Any) -> str:
    """The inline style that shows the marked part of the screenshot enlarged.

    The page sends the marked box as fractions of the viewport ("left,top,width,height" in
    ``client["spot"]``) and the viewport as "WxH". The picture is the viewport, so a CSS
    background scaled by the box and moved to it shows just that part, with some of the
    page around it for context. Nothing here is trusted: a bad value gives no crop.
    """
    if not isinstance(client, dict):
        return ""
    try:
        left, top, width, height = (float(part) for part in str(client.get("spot", "")).split(","))
        view_w, view_h = (float(part) for part in str(client.get("viewport", "")).split("x"))
    except ValueError:
        return ""
    values = (left, top, width, height, view_w, view_h)
    if any(v != v or v in (float("inf"), float("-inf")) for v in values) or min(view_w, view_h) < 1:
        return ""
    if width <= 0 or height <= 0:
        return ""
    # Some page around the spot; never a sliver, so at least a third of the width.
    pad_x, pad_y = 0.04, 0.06
    region_w = min(1.0, max(0.35, width + 2 * pad_x))
    region_h = min(1.0, max(0.12, height + 2 * pad_y))
    region_l = min(max(left + width / 2 - region_w / 2, 0.0), 1.0 - region_w)
    region_t = min(max(top + height / 2 - region_h / 2, 0.0), 1.0 - region_h)
    size_x, size_y = 100 / region_w, 100 / region_h
    pos_x = 0.0 if region_w >= 1 else region_l / (1 - region_w) * 100
    pos_y = 0.0 if region_h >= 1 else region_t / (1 - region_h) * 100
    ratio = (region_w * view_w) / (region_h * view_h)
    return (
        f"background-size:{size_x:.2f}% {size_y:.2f}%;"
        f"background-position:{pos_x:.2f}% {pos_y:.2f}%;"
        f"aspect-ratio:{ratio:.3f}"
    )


def _float01(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if number != number:  # NaN
        return 0.0
    return min(max(number, 0.0), 1.0)


def _next_number() -> int:
    """The next TS-number, under a transaction lock so two saves never take the same one."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('feedback.pagecomment.number'))")
    top = PageComment.objects.aggregate(top=Max("number"))["top"] or 0
    return int(top) + 1


def create(user: Any, data: dict[str, Any]) -> PageComment:
    """Save one comment from the browser's fields. Raises `Refused` with a reason."""
    body = _cut(data.get("body"), m.BODY_MAX)
    if not body:
        raise Refused("Kommentaar on tühi.")
    page = pages.page_for(str(data.get("path") or ""))
    if page is None:
        raise Refused("Sellele lehele ei saa tagasisidet jätta.")
    since = timezone.now() - timedelta(hours=1)
    if PageComment.objects.filter(author=user, created_at__gte=since).count() >= HOURLY_LIMIT:
        raise Refused("Liiga palju kommentaare tunni jooksul.")
    matter_id = None
    if page.matter_id:
        from app.matters.models import Matter

        if Matter.objects.filter(pk=page.matter_id).exists():
            matter_id = page.matter_id
    with transaction.atomic():
        comment = PageComment.objects.create(
            number=_next_number(),
            author=user,
            page_type=page.page_type,
            page_family=page.page_family,
            path=page.path[: m.PATH_MAX],
            page_title=_cut(data.get("page_title"), m.TITLE_MAX),
            matter_id=matter_id,
            selector=_cut(data.get("selector"), m.SELECTOR_MAX),
            element_text=_cut(data.get("element_text"), m.ELEMENT_TEXT_MAX),
            context_heading=_cut(data.get("context_heading"), m.TITLE_MAX),
            selected_text=_cut(data.get("selected_text"), m.SELECTED_TEXT_MAX),
            selection_before=str(data.get("selection_before") or "")[-m.AROUND_MAX :],
            selection_after=str(data.get("selection_after") or "")[: m.AROUND_MAX],
            offset_x=_float01(data.get("offset_x")),
            offset_y=_float01(data.get("offset_y")),
            body=body,
            screenshot=decode_screenshot(data.get("screenshot")),
            client=_client(data.get("client")),
        )
    logger.info("feedback comment %s saved on %s", comment.code, comment.page_type)
    return comment


def clear_text_about(matter_id: Any) -> int:
    """A permanently deleted Teema's comments stop saying anything about it.

    The number, the author, the page's kind and the status stay, so the list keeps its
    count; the words, the picture and the address's query go (docs/adr/0263, 0165 §5).
    """
    comments = PageComment.objects.select_for_update().filter(matter_id=matter_id)
    cleared = 0
    for comment in comments.defer("screenshot"):
        comment.path = pages.path_only(comment.path)
        comment.body = TOMBSTONE_TITLE
        for name in TEXT_ABOUT_THE_PAGE:
            setattr(comment, name, "")
        comment.screenshot = None
        comment.save(
            update_fields=["path", "body", "screenshot", *TEXT_ABOUT_THE_PAGE, "updated_at"]
        )
        cleared += 1
    return cleared


def on_matter_deleted_for_good(*, matter_id: Any, **_kwargs: Any) -> None:
    clear_text_about(matter_id)


def visible(user: Any, *, sees_all: bool) -> QuerySet[PageComment]:
    queryset = PageComment.objects.defer("screenshot").select_related(
        "author", "resolved_by", "matter"
    )
    if sees_all:
        return queryset
    if not getattr(user, "pk", None):
        return queryset.none()
    return queryset.filter(author=user)


def on_page(queryset: QuerySet[PageComment], raw_path: str) -> QuerySet[PageComment]:
    """The open comments left on this address (any query string)."""
    path = pages.clean_path(raw_path)
    if path is None:
        return queryset.none()
    bare = pages.path_only(path)
    return queryset.filter(Q(path=bare) | Q(path__startswith=f"{bare}?")).filter(
        status=FeedbackStatus.OPEN
    )


def set_status(comment: PageComment, user: Any, status: str, note: str = "") -> PageComment:
    if status not in FeedbackStatus.values:
        raise Refused("Tundmatu olek.")
    comment.status = status
    comment.resolution_note = _cut(note, m.NOTE_MAX)
    if status == FeedbackStatus.OPEN:
        comment.resolved_by = None
        comment.resolved_at = None
    else:
        comment.resolved_by = user if getattr(user, "pk", None) else None
        comment.resolved_at = timezone.now()
    comment.save(
        update_fields=["status", "resolution_note", "resolved_by", "resolved_at", "updated_at"]
    )
    logger.info("feedback comment %s set to %s", comment.code, status)
    return comment


def edit_body(comment: PageComment, body: str) -> PageComment:
    text = _cut(body, m.BODY_MAX)
    if not text:
        raise Refused("Kommentaar on tühi.")
    comment.body = text
    comment.save(update_fields=["body", "updated_at"])
    return comment


def clear_old_screenshots(*, now: datetime | None = None, dry_run: bool = False) -> int:
    """Drop the pictures of comments closed more than `SCREENSHOT_KEEP_DAYS` ago; how many."""
    cutoff = (now or timezone.now()) - timedelta(days=SCREENSHOT_KEEP_DAYS)
    old = PageComment.objects.exclude(status=FeedbackStatus.OPEN).filter(
        resolved_at__lt=cutoff, screenshot__isnull=False
    )
    return old.count() if dry_run else old.update(screenshot=None)


# -- presenting -------------------------------------------------------------------


def matter_label(comment: PageComment) -> str:
    matter = comment.matter
    if matter is None:
        return ""
    reference = getattr(matter, "display_reference", "") or ""
    return str(reference)


def as_dict(comment: PageComment, *, with_body: bool = True) -> dict[str, Any]:
    """The JSON shape the page script, the export and the MCP tools share."""
    author = comment.author
    resolver = comment.resolved_by
    return {
        "id": str(comment.pk),
        "number": comment.number,
        "code": comment.code,
        "status": comment.status,
        "status_label": FeedbackStatus(comment.status).label,
        "created_at": comment.created_at.isoformat(),
        "author": person(author),
        "author_id": str(comment.author_id),
        "page_family": comment.page_family,
        "page_family_label": pages.family_label(comment.page_family, comment.page_title),
        "page_type": comment.page_type,
        "path": comment.path,
        "page_title": comment.page_title,
        "matter": matter_label(comment) or None,
        "selector": comment.selector,
        "element_text": comment.element_text,
        "context_heading": comment.context_heading,
        "selected_text": comment.selected_text,
        "selection_before": comment.selection_before,
        "selection_after": comment.selection_after,
        "offset_x": comment.offset_x,
        "offset_y": comment.offset_y,
        "body": comment.body if with_body else "",
        "client": comment.client,
        "resolved_by": person(resolver) if resolver else None,
        "resolved_at": comment.resolved_at.isoformat() if comment.resolved_at else None,
        "resolution_note": comment.resolution_note,
    }


def person(user: Any) -> str:
    """A person's shown name, never their e-mail address."""
    if user is None:
        return ""
    return str(getattr(user, "display_name", "") or "").strip() or "—"


@dataclass
class Group:
    family: str
    label: str
    open_count: int = 0
    comments: list[PageComment] = field(default_factory=list)
    #: (selector, count of comments, count of distinct pages) for spots hit more than once.
    shared_spots: list[tuple[str, int, int]] = field(default_factory=list)


def grouped(comments: list[PageComment]) -> list[Group]:
    """By page family, the families with open comments first, newest first inside."""
    groups: OrderedDict[str, Group] = OrderedDict()
    for comment in comments:
        group = groups.get(comment.page_family)
        if group is None:
            group = groups[comment.page_family] = Group(
                family=comment.page_family,
                label=pages.family_label(comment.page_family, comment.page_title),
            )
        group.comments.append(comment)
        if comment.status == FeedbackStatus.OPEN:
            group.open_count += 1
    for group in groups.values():
        spots: dict[str, tuple[int, set[str]]] = {}
        for comment in group.comments:
            if not comment.selector:
                continue
            count, paths = spots.get(comment.selector, (0, set()))
            paths.add(pages.path_only(comment.path))
            spots[comment.selector] = (count + 1, paths)
        group.shared_spots = sorted(
            ((sel, n, len(p)) for sel, (n, p) in spots.items() if n > 1 and len(p) > 1),
            key=lambda row: -row[1],
        )
    return sorted(groups.values(), key=lambda g: (g.open_count == 0, -g.open_count, g.label))
