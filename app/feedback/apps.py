from django.apps import AppConfig


class FeedbackConfig(AppConfig):
    name = "app.feedback"
    label = "feedback"
    verbose_name = "Tagasiside"

    def ready(self) -> None:
        from app.core.extensions import register_nightly_part
        from app.feedback import services
        from app.matters.deletion import matter_deleted_for_good

        matter_deleted_for_good.connect(
            services.on_matter_deleted_for_good, dispatch_uid="feedback.clear_deleted_teema"
        )
        register_nightly_part("pictures_deleted", services.clear_old_screenshots)
