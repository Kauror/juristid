from typing import Any

from django.apps import AppConfig


def _link_visible(request: Any) -> bool:
    from app.stats_chat.access import may_ask

    return may_ask(getattr(request, "user", None))


class StatsChatConfig(AppConfig):
    name = "app.stats_chat"
    label = "stats_chat"
    verbose_name = "Küsi andmetelt"

    def ready(self) -> None:
        # The module hangs its link on the top menu; the core only reads the registry
        # (app.core.extensions), so without this app the menu is what it was.
        from app.core.extensions import MenuLink, register_menu_link

        register_menu_link(MenuLink("kusi", "Küsi", "stats_chat:ask", _link_visible))

        from app.matters.deletion import matter_deleted_for_good
        from app.stats_chat import deleted_teema

        matter_deleted_for_good.connect(
            deleted_teema.on_matter_deleted_for_good, dispatch_uid="stats_chat.clear_deleted_teema"
        )
