from django.apps import AppConfig


class McpWritesConfig(AppConfig):
    """Proposed, approved and executed MCP writes (docs/adr/0189)."""

    name = "app.mcp_writes"
    label = "mcp_writes"
    verbose_name = "MCP muudatused"

    def ready(self) -> None:
        from app.matters.deletion import matter_deleted_for_good
        from app.mcp_writes import deleted_teema

        matter_deleted_for_good.connect(
            deleted_teema.on_matter_deleted_for_good, dispatch_uid="mcp_writes.clear_deleted_teema"
        )
