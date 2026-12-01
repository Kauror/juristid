from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = "app.accounts"
    label = "accounts"
    verbose_name = "Kasutajad"

    def ready(self) -> None:
        # `mcp` and `mcp-writer` read people through the password-less view
        # (app/accounts/mcp_view.py, SEC-FOLLOWUPS C(1)); every other process
        # keeps the table.
        from app.accounts.mcp_view import use_the_view_in_mcp_processes

        use_the_view_in_mcp_processes()
