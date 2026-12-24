from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "app.core"
    label = "core"
    verbose_name = "Alus"

    def ready(self) -> None:
        from django.core.signals import got_request_exception, request_finished

        from app.core import (
            checks,  # noqa: F401  (registers system checks)
            failures,
        )

        got_request_exception.connect(failures.unhandled, dispatch_uid="failures.unhandled")
        request_finished.connect(failures.finished, dispatch_uid="failures.finished")
