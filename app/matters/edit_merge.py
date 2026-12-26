"""Two people on `Muuda teemat`: a save changes only what its person changed.

Owner, 22.12.2026. The page posts every field it holds. The revision guard
(`guard_matter_revision`) already refused a page filled before somebody else's
save, but the refused page then held all its old values, and the second press
wrote every one of them: a corrected summary took a colleague's hand-over back.

So the page also carries what the record held when it was opened (`base`,
signed). A save from an older page is compared three ways, field by field:

* not changed on this page → the record's present value stands;
* changed here only → this page's value is saved;
* changed in both, to different values → the page comes back with both, and the
  second press is a decision about exactly those fields.

Fields that are one answer in two boxes (Valdkond and its «Muu», Õigusakt and
its «Muu», Saatja and its typed name) are compared as one.

The save itself still goes through `workspace.edit_matter` under the revision
the comparison was made against, so a third save in between is refused as ever.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from django.core import signing
from django.core.exceptions import ValidationError

from app.core.dates import format_estonian_date
from app.matters.models import Matter
from app.matters.response_deadlines import deadline_revision

SALT = "matters.matter_edit.base"

#: One answer each, in the order the page asks: the name the page's labels use
#: (`matter_edit_conflict_changes`) → the values it is made of.
ANSWERS: dict[str, tuple[str, ...]] = {
    "title": ("title",),
    "aliases": ("aliases",),
    "brief_summary": ("brief_summary",),
    "owner": ("owner",),
    "track": ("track",),
    "stage": ("stage",),
    "received_date": ("received_date",),
    "response_deadline": ("response_deadline",),
    "policy_areas": ("policy_areas", "policy_area_other"),
    "legal_instruments": ("legal_instruments", "legal_instrument_other"),
    "source_organisations": ("source_organisations", "sender_name"),
}

#: What the page asks about a *changed* deadline; meaningless once the deadline
#: on the page is the stored one.
_DEADLINE_QUESTIONS = (
    "change",
    "previous_outcome",
    "previous_submission",
    "previous_note",
    "previous_answer_kind",
    "previous_answered_on",
)


def held_values(matter: Matter) -> dict[str, Any]:
    """What the record holds, as plain comparable values."""
    return {
        "title": matter.title,
        "aliases": list(matter.aliases or []),
        "brief_summary": _text(matter.brief_summary),
        "owner": _pk(matter.owner_id),
        "track": matter.track or "",
        "stage": _pk(matter.stage_id),
        "received_date": matter.received_date.isoformat() if matter.received_date else "",
        "response_deadline": (
            matter.response_deadline.isoformat() if matter.response_deadline else ""
        ),
        "policy_areas": _pks(matter.policy_areas.all()),
        "policy_area_other": _text(matter.policy_area_other),
        "legal_instruments": _pks(matter.legal_instruments.all()),
        "legal_instrument_other": _text(matter.legal_instrument_other),
        "source_organisations": _pks(matter.source_organisations.all()),
        "sender_name": "",
    }


def page_base(matter: Matter, link: Any) -> str:
    """The hidden `base` a freshly opened page carries."""
    values = {
        **held_values(matter),
        "link": link.url if link is not None else "",
        "request": deadline_revision(matter),
    }
    return signing.dumps(values, salt=SALT, compress=True)


def read_base(raw: str | None) -> dict[str, Any] | None:
    """The page's `base`, or ``None`` for a page without one or a changed one."""
    if not raw:
        return None
    try:
        values = signing.loads(raw, salt=SALT)
    except signing.BadSignature:
        return None
    return values if isinstance(values, dict) else None


def rebase_link(raw: str | None, link: Any) -> str:
    """The page's own `base` with only the link moved on to the stored one."""
    base = read_base(raw)
    if base is None:
        return raw or ""
    return signing.dumps(
        {**base, "link": link.url if link is not None else ""}, salt=SALT, compress=True
    )


@dataclass
class Merged:
    """The POST to go on with, and the answers both people changed."""

    post: Any
    both_changed: set[str] = field(default_factory=set)


def merge_page(
    *, post: Any, base: dict[str, Any], current: Matter, link: Any, form: Any, revision: str
) -> Merged:
    """The posted page with everybody else's changes taken over (module docstring).

    ``form`` is the page's form bound to ``post``, read one field at a time: a
    rule between two fields (a deadline before the arrival) is judged on the
    merged page, never on this half of it.
    """
    stored = held_values(current)
    mine = _posted_values(form, stored=stored, base=base)
    merged = Merged(post=post.copy())
    for name, parts in ANSWERS.items():
        was = [base.get(part) for part in parts]
        now = [stored[part] for part in parts]
        if name == "response_deadline" and now == was and _new_request_since(base, current):
            # A new request due on the same day: what this page says about the
            # deadline was said about the request before it.
            if [mine[part] for part in parts] == was:
                _take_over(merged.post, name, current=current)
            else:
                merged.both_changed.add(name)
            continue
        if now == was:
            continue
        posted = [mine[part] for part in parts]
        if posted == was:
            _take_over(merged.post, name, current=current)
        elif posted != now:
            merged.both_changed.add(name)
    merge_link(merged.post, base=base, link=link)
    merged.post["revision"] = revision
    merged.post["base"] = page_base(current, link)
    return merged


def _new_request_since(base: dict[str, Any], current: Matter) -> bool:
    return "request" in base and base["request"] != deadline_revision(current)


def merge_link(post: Any, *, base: dict[str, Any], link: Any) -> None:
    """The `Menetluse link` box, when this person did not touch it.

    Somebody else's correction, addition or removal stands. A box they did
    change goes on as posted, and the link's own guard judges it
    (`correct_procedural_link`, `remove_matter_record`).
    """
    if "menetlus-url" not in post or "link" not in base:
        return
    if str(post.get("menetlus-url") or "").strip() != base["link"]:
        return
    post["menetlus-url"] = link.url if link is not None else ""
    post["menetlus-revision"] = link.revision_token if link is not None else ""


def _posted_values(form: Any, *, stored: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """Each value as this page posted it; one nobody could post reads as the base."""
    values: dict[str, Any] = {}
    for name in stored:
        bound = form.fields[name]
        # A disabled field (an owner this person may not change, a fact Lovable
        # owns) and a box the POST does not carry say nothing.
        if bound.disabled or (name in ("aliases", "track") and name not in form.data):
            values[name] = base.get(name)
            continue
        raw = form[name].data
        try:
            values[name] = _plain(bound.clean(raw))
        except ValidationError:
            # An unreadable answer is still this person's own: never replaced.
            # The answer the page was opened on is not one, though it may no
            # longer be offered — an owner who has left meanwhile.
            same = isinstance(raw, str) and raw == str(base.get(name) or "")
            values[name] = base.get(name) if same else object()
    values["source_organisations"] = sorted(
        {
            *_listed(values["source_organisations"]),
            *(str(pk) for pk in form["source_organisations_other"].data or []),
        }
    )
    if not form["policy_area_other_selected"].data:
        values["policy_area_other"] = ""
    held = form.data.getlist("legal_instruments") if hasattr(form.data, "getlist") else []
    from app.matters.form_fields import HELD_LEGAL_INSTRUMENTS_VALUE

    if HELD_LEGAL_INSTRUMENTS_VALUE in held:
        # «Jäta alles» keeps what the page was opened on.
        values["legal_instruments"] = base.get("legal_instruments")
    return values


def _take_over(post: Any, name: str, *, current: Matter) -> None:
    """Put the record's present answer where the page's untouched one was."""
    from app.matters.matter_edit_forms import edit_initial

    held = edit_initial(current)
    if name in ("received_date", "response_deadline"):
        day = held[name]
        post[name] = format_estonian_date(day) if day else ""
        if name == "response_deadline":
            for question in _DEADLINE_QUESTIONS:
                post.pop(question, None)
    elif name == "aliases":
        post[name] = "\n".join(held[name])
    elif name == "policy_areas":
        post.setlist(name, [str(pk) for pk in held[name]])
        post["policy_area_other"] = held["policy_area_other"] or ""
        if held["policy_area_other_selected"]:
            post["policy_area_other_selected"] = "on"
        else:
            post.pop("policy_area_other_selected", None)
    elif name == "legal_instruments":
        post.setlist(name, [str(value) for value in held[name]])
        post["legal_instrument_other"] = held["legal_instrument_other"] or ""
    elif name == "source_organisations":
        post.setlist(name, [str(pk) for pk in held[name]])
        post.setlist("source_organisations_other", [])
        post["sender_name"] = ""
    else:
        post[name] = str(held[name] or "")


def _plain(value: Any) -> Any:
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "pk"):
        return str(value.pk)
    if hasattr(value, "model"):
        return _pks(value)
    if isinstance(value, (list, tuple, set)):
        if any(hasattr(item, "pk") for item in value):
            return _pks(value)
        return [str(item) for item in value]
    return _text(value)


def _listed(value: Any) -> list[str]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str:
    return str(value or "").replace("\r\n", "\n").strip()


def _pk(value: Any) -> str:
    return str(value) if value else ""


def _pks(items: Any) -> list[str]:
    return sorted(str(item.pk) for item in items)
