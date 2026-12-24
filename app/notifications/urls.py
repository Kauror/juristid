from django.urls import path

from app.notifications import views

app_name = "notifications"

urlpatterns = [
    path("", views.reminder_list, name="list"),
    path("kell/", views.bell_count, name="bell"),
    # The bell's panel and its further pages (UI-01): GETs that mark nothing.
    path("paneel/", views.panel, name="panel"),
    # The Minu asjad block, redrawn after an answer given elsewhere (UI-01).
    path("plokk/", views.block, name="block"),
    # «Märgi kõik loetuks», up to the boundary the panel or page was drawn with.
    path("koik-loetuks/", views.mark_all_read, name="mark_all_read"),
    path("seaded/", views.notification_settings, name="settings"),
    path("seaded/taasta/", views.reset_settings, name="reset_settings"),
    # «Kontrollitud» (`/<pk>/kontrollitud/`) was retired by the owner on
    # 2026-10-30: a stale POST there is a 404 and writes nothing.
    # «Sulge…» (`/<pk>/sulge/`) and «Peida» (`/teade/<id>/peida/`) were retired
    # by the owner on 2026-11-02: a stale POST there is a 404 and writes nothing.
    path("<uuid:pk>/edasi/", views.defer, name="defer"),
    # The reader's own receipt on a commencement prompt — not an answer.
    path("<uuid:pk>/loetud/", views.mark_reminder_read, name="reminder_read"),
    path("<uuid:pk>/lugemata/", views.mark_reminder_unread, name="reminder_unread"),
    # A personal deadline notification's own presentation state (docs/adr/0198).
    path("teade/<uuid:notification_id>/loetud/", views.mark_read, name="read"),
    path("teade/<uuid:notification_id>/lugemata/", views.mark_unread, name="unread"),
    # «Uus asi» read and unread without opening the Teema (ADR 0051, UI-01).
    path("uus-asi/<uuid:notice_id>/loetud/", views.mark_assignment_read, name="assignment_read"),
    path(
        "uus-asi/<uuid:notice_id>/lugemata/",
        views.mark_assignment_unread,
        name="assignment_unread",
    ),
    # «Lisa meeldetuletus»: the reader's own reminders (owner, 2026-11-16).
    path("meeldetuletus/<uuid:matter_id>/lisa/", views.personal_create, name="personal_create"),
    path("meeldetuletus/<uuid:pk>/loetud/", views.personal_read, name="personal_read"),
    path("meeldetuletus/<uuid:pk>/lugemata/", views.personal_unread, name="personal_unread"),
    path("meeldetuletus/<uuid:pk>/muuda/", views.personal_change, name="personal_change"),
    path("meeldetuletus/<uuid:pk>/eemalda/", views.personal_remove, name="personal_remove"),
    # «Registris uus dokument» (docs/adr/0217 §6).
    path("registrid/<uuid:pk>/loetud/", views.register_read, name="register_read"),
    path("registrid/<uuid:pk>/lugemata/", views.register_unread, name="register_unread"),
    path("uued-eelnoud/<uuid:pk>/loetud/", views.candidates_read, name="candidates_read"),
    path("uued-eelnoud/<uuid:pk>/lugemata/", views.candidates_unread, name="candidates_unread"),
    # «Registri kontroll ebaõnnestus», an administrator's own (docs/adr/0276).
    path("registri-rike/<uuid:pk>/loetud/", views.register_alert_read, name="register_alert_read"),
    path(
        "registri-rike/<uuid:pk>/lugemata/",
        views.register_alert_unread,
        name="register_alert_unread",
    ),
]
