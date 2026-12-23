"""File a `Märge` the way the retired `+ Märge · Tavaline` panel did, without its door.

`matters:add_note` had no page since `Tavaline` left `+ Lisa` on 2026-10-07
(docs/adr/0143); it survived as a test-only route until its uses moved (owner
decision D9, INV-04). The behaviour those tests assert was never the route's:
the rules are `MatterProgressForm`'s (what the panel accepts) and
`workspace.add_procedural_development`'s (what one save writes, in one
transaction) — the use case register_watch's «Lisa teemale» still calls. This
helper runs exactly those two, with the arguments the route passed, so a test
asserts the same outcome without a write door shipping in the URL
configuration.

What it does not do is what only HTTP did: sign-in, visibility and the
writer check. Those are asserted on the real routes (`update_field`,
`add_engagement_compact`, …) in their own tests.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from django.http import QueryDict
from django.utils.datastructures import MultiValueDict

from app.core.errors import DomainError
from app.matters import legal_process, workspace
from app.matters.rail_and_note_forms import MatterProgressForm
from app.matters.stage_episodes import offered_next_stages
from app.workflow.follow_ups import FollowUpClosureUnconfirmed


@dataclass
class Filed:
    """What one save came to: stored, refused by the form, or refused by the use case."""

    form: MatterProgressForm
    result: Any = None
    error: str = ""
    closure_unconfirmed: bool = False
    errors: dict[str, list[str]] = field(default_factory=dict)

    @property
    def stored(self) -> bool:
        return self.result is not None


def _post_data(data: dict[str, Any]) -> tuple[QueryDict, MultiValueDict[str, Any]]:
    """Split a test-client style payload into POST fields and uploaded files."""
    post = QueryDict(mutable=True)
    files: MultiValueDict[str, Any] = MultiValueDict()
    for key, value in data.items():
        values = value if isinstance(value, list | tuple) else [value]
        for item in values:
            if hasattr(item, "read"):
                files.appendlist(key, item)
            else:
                post.appendlist(key, str(item))
    return post, files


def file_marge(*, matter: Any, author: Any, data: dict[str, Any] | None = None) -> Filed:
    """The panel's form and the use case, as the retired route composed them."""
    # Read fresh, as the route's `get_visible_matter` did: a caller's instance
    # may be older than what an earlier save stored.
    matter = type(matter).objects.get(pk=matter.pk)
    post, files = _post_data(data or {})
    phases = legal_process.phase_context(matter=matter)
    rows, _added = legal_process.timeline_step_rows(matter=matter, user=author)
    form = MatterProgressForm(
        post,
        files,
        phases=phases,
        phase_offers=legal_process.phase_date_offers(phases=phases, rows=rows),
        next_stages=offered_next_stages(matter),
    )
    if not form.is_valid():
        return Filed(form=form, errors={key: list(value) for key, value in form.errors.items()})
    try:
        result = workspace.add_procedural_development(
            matter=matter,
            author=author,
            title=form.cleaned_data["title"],
            occurred_on=form.cleaned_data.get("occurred_on_value"),
            occurred_on_precision=form.cleaned_data["occurred_on_precision"],
            note="",
            stage=form.cleaned_data.get("stage"),
            as_next_step=form.cleaned_data["as_next_step"],
            date_phase=form.cleaned_data["date_phase"],
            uploads=form.cleaned_data["attachments"],
            follow_ups_confirmed=form.cleaned_data.get("confirm_follow_up_closure", False),
        )
    except FollowUpClosureUnconfirmed as refusal:
        return Filed(form=form, error=str(refusal), closure_unconfirmed=True)
    except DomainError as error:
        return Filed(form=form, error=str(error))
    return Filed(form=form, result=result)
