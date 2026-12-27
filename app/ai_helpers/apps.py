from contextlib import AbstractContextManager
from typing import Any

from django.apps import AppConfig


def _same_reading(version: Any) -> AbstractContextManager[list[Any]]:
    from app.ai_helpers.proposal_listing import same_reading

    return same_reading(version)


def _koda_news(*, dry_run: bool = False, now: Any = None) -> int:
    from app.ai_helpers import news_watch

    return 0 if dry_run else news_watch.run(now=now)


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
