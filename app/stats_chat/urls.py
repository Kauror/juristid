"""«Küsi andmetelt» routes, mounted at ``/statistika/kusi/`` (docs/adr/0260)."""

from django.urls import path

from app.stats_chat import views

urlpatterns = [
    path("", views.ask_page, name="ask"),
    path("kusi/", views.ask_post, name="ask_post"),
]
