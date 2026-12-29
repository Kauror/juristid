from django.apps import AppConfig


class ReportingConfig(AppConfig):
    name = "app.reporting"
    label = "reporting"
    verbose_name = "Statistika"

    def ready(self) -> None:
        from app.ai_helpers import valdkond
        from app.reporting import classification

        valdkond.ask_areas_at(classification)
