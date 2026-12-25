from typing import Any

from django.apps import AppConfig


class McpServerConfig(AppConfig):
    """The read-only MCP server for AI clients (docs/adr/0185).

    An installed app for its management commands (`run_mcp_server`,
    `check_mcp_server`) and nothing else: it owns no models and no migrations,
    and it answers only through the services the pages use, as the reader a
    verified access token names.
    """

    name = "app.mcp_server"
    label = "mcp_server"
    verbose_name = "MCP server"

    def ready(self) -> None:
        # «Minu statistika töölaud» repeats the reads that count through this
        # (docs/adr/0281 §13); reporting itself never imports this app.
        # Loaded on the first use: a management command that draws no tile does not wait.
        from app.reporting.saved_query import register

        def opened(recipe: Any) -> Any:
            from app.mcp_server.saved_reads import SavedRead

            return SavedRead(recipe)

        register(opened)
