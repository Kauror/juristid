from django.apps import AppConfig


class FeedbackConfig(AppConfig):
    name = "app.feedback"
    label = "feedback"
    verbose_name = "Tagasiside"

    def ready(self) -> None:
        from app.feedback import services
        from app.matters.deletion import matter_deleted_for_good

        matter_deleted_for_good.connect(
            services.on_matter_deleted_for_good, dispatch_uid="feedback.clear_deleted_teema"
        )
