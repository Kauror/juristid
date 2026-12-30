from typing import Any

from django.apps import AppConfig


def _tab_visible(request: Any) -> bool:
    from app.stats_chat.access import may_ask

    return may_ask(getattr(request, "user", None))


class StatsChatConfig(AppConfig):
    name = "app.stats_chat"
    label = "stats_chat"
    verbose_name = "Küsi andmetelt"

    def ready(self) -> None:
        # The module hangs its tab on Statistika; the core only reads the registry
        # (app.core.extensions), so without this app the strip is what it was.
        from app.core.extensions import Tab, register_statistika_tab

        register_statistika_tab(Tab("kusi", "Küsi", "stats_chat:ask", _tab_visible))

        from app.matters.deletion import matter_deleted_for_good
        from app.stats_chat import deleted_teema

        matter_deleted_for_good.connect(
            deleted_teema.on_matter_deleted_for_good, dispatch_uid="stats_chat.clear_deleted_teema"
        )
