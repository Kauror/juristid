from contextlib import AbstractContextManager
from typing import Any

from django.apps import AppConfig


def _same_reading(version: Any) -> AbstractContextManager[list[Any]]:
    from app.ai_helpers.proposal_listing import same_reading

    return same_reading(version)


def _matter_deleted_for_good(*, matter_id: Any, **_kwargs: Any) -> None:
    from app.ai_helpers import news_match, past_positions

    past_positions.clear_passages_of(matter_id)
    news_match.clear_reasons_of(matter_id)


def _koda_news(*, dry_run: bool = False, now: Any = None) -> int:
    from app.ai_helpers import news_watch

    return 0 if dry_run else news_watch.run(now=now)


def _koda_overviews(*, dry_run: bool = False, now: Any = None) -> int:
    from app.ai_helpers import overview_watch

    return 0 if dry_run else overview_watch.run(now=now)


class AiHelpersConfig(AppConfig):
    name = "app.ai_helpers"
    label = "ai_helpers"
    verbose_name = "AI abilised"

    def ready(self) -> None:
        # A file read again is not a new opinion to send to the model.
        from app.documents.rereading import keep_up_with

        keep_up_with(_same_reading)

        from app.core.extensions import register_nightly_part

        register_nightly_part("koda_news_suggested", _koda_news)
        register_nightly_part("koda_overviews_suggested", _koda_overviews)

        # Another Teema's earlier positions may hold a passage of the deleted one's opinion.
        from app.matters.deletion import matter_deleted_for_good

        matter_deleted_for_good.connect(
            _matter_deleted_for_good, dispatch_uid="ai_helpers.clear_deleted_teema"
        )
