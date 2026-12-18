"""Tagasiside's routes for the page script, mounted at ``/tagasiside/`` (docs/adr/0263)."""

from django.urls import path

from app.feedback import views

urlpatterns = [
    path("", views.create, name="create"),
    path("lehel/", views.on_page, name="on_page"),
    path("<uuid:pk>/pilt.png", views.screenshot, name="screenshot"),
    path("<uuid:pk>/olek/", views.set_status, name="set_status"),
    path("<uuid:pk>/muuda/", views.edit, name="edit"),
    path("<uuid:pk>/kustuta/", views.delete, name="delete"),
]
