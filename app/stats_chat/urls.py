"""«Küsi andmetelt» routes, mounted at ``/statistika/kusi/`` (docs/adr/0260)."""

from django.urls import path

from app.stats_chat import views

urlpatterns = [
    path("", views.ask_page, name="ask"),
    path("kusi/", views.ask_post, name="ask_post"),
    path("<uuid:pk>/olek/", views.state, name="state"),
    path("<uuid:pk>/hinnang/", views.feedback, name="feedback"),
    path("<uuid:pk>/tabel-<int:index>.csv", views.table_csv, name="table_csv"),
    path("<uuid:pk>/tabel-<int:index>.xlsx", views.table_xlsx, name="table_xlsx"),
    path("<uuid:pk>/tabel-<int:index>/toolauale/", views.pin, name="pin"),
    path("<uuid:pk>/vastus.xlsx", views.answer_xlsx, name="answer_xlsx"),
    # The technical administrator's settings, drawn in the Haldus shell.
    path("haldus/", views.admin_page, name="admin"),
    path("haldus/salvesta/", views.admin_save, name="admin_save"),
]
