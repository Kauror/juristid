from django.urls import path

from app.documents import views

urlpatterns = [
    path("teema/<uuid:matter_id>/laadi-ules/", views.upload_evidence, name="upload_evidence"),
    path("<uuid:pk>/uus-versioon/", views.add_version, name="add_version"),
    path("<uuid:pk>/liik/", views.change_role, name="change_role"),
    path("<uuid:pk>/pealkiri/", views.rename, name="rename"),
    path("<uuid:pk>/eemalda/", views.remove, name="remove"),
    path("tõend/<uuid:pk>/", views.download, name="download"),
    path("tõend/<uuid:pk>/ava/", views.open_inline, name="open"),
    path("pisipilt/<uuid:pk>/", views.thumbnail, name="thumbnail"),
    path("<uuid:pk>/paneel/", views.document_panel, name="document_panel"),
    path("<uuid:pk>/", views.document_detail, name="document_detail"),
]
