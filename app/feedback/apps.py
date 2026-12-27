from django.apps import AppConfig


class FeedbackConfig(AppConfig):
    name = "app.feedback"
    label = "feedback"
    verbose_name = "Tagasiside"

    def ready(self) -> None:
        from app.core.extensions import register_nightly_part
        from app.feedback import services

        register_nightly_part("pictures_deleted", services.clear_old_screenshots)
