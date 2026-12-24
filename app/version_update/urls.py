from django.urls import path

from app.version_update import views

urlpatterns = [
    path("sulgemine/", views.closing, name="closing"),
]
