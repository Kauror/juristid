from django.urls import path

from app.other_work import views

urlpatterns = [
    path("", views.work_list, name="list"),
    path("uus/", views.work_create, name="create"),
    path("<uuid:pk>/", views.work_detail, name="detail"),
    path("<uuid:pk>/muuda/", views.work_edit, name="edit"),
    path("<uuid:pk>/lopeta/", views.work_end, name="end"),
    path("<uuid:pk>/ava-uuesti/", views.work_reopen, name="reopen"),
    path("<uuid:pk>/kustuta/", views.work_delete, name="delete"),
    path("<uuid:pk>/seotud/", views.relate, name="relate"),
    path("<uuid:pk>/seotud/<uuid:other_id>/eemalda/", views.unrelate, name="unrelate"),
    path("<uuid:pk>/aastad/<uuid:year_id>/muuda/", views.year_edit, name="year_edit"),
    path("<uuid:pk>/aastad/<uuid:year_id>/kustuta/", views.year_remove, name="year_remove"),
    path("<uuid:pk>/read/", views.row_add, name="row_add"),
    path("<uuid:pk>/read/<uuid:row_id>/muuda/", views.row_edit, name="row_edit"),
    path("<uuid:pk>/read/<uuid:row_id>/kustuta/", views.row_remove, name="row_remove"),
]
