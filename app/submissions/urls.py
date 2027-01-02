"""Arvamused: the workspace, then the Matter-scoped write actions.

The reading routes come first and are exact paths, so none can shadow the
``teema/<uuid>/…`` actions below them. `/arvamused/` was already the mount point
for the write surfaces; giving it a page is what turns it into a destination
somebody can navigate to rather than a prefix that only ever appeared in a form
action.

Since ``docs/adr/0047`` the workspace is no longer offered on the bar — it is a
section of the Teemad page. Nothing here changed for that: every route below
still resolves, still carries its own filters and its own pager, and is still
where «Vaata kõiki arvamusi» leads. What was added is one more exact path,
``plokk/``, which answers the embedded section's own live search.
"""

from django.urls import path

from app.submissions import loose_file_views, views, workspace_views

urlpatterns = [
    path("", workspace_views.sent, name="sent"),
    path("arhiiv/", workspace_views.archive, name="archive"),
    # «Failid teemata»: files that belong to no Teema yet (docs/adr/0289).
    path("failid/", loose_file_views.loose_list, name="loose_files"),
    path("failid/teemad/", loose_file_views.loose_teemad, name="loose_teemad"),
    path("failid/seo/", loose_file_views.loose_tie, name="loose_tie"),
    path("failid/<uuid:pk>/", loose_file_views.loose_detail, name="loose_detail"),
    path("failid/<uuid:pk>/fail/", loose_file_views.loose_file, name="loose_file"),
    path("failid/<uuid:pk>/eemalda/", loose_file_views.loose_untie, name="loose_untie"),
    # The Arvamused section on the Teemad page, as a fragment.
    #
    # A route of its own rather than an `HX-Request` branch on the register,
    # because the register already has one: `matters.register_views._wants_fragment`
    # answers *any* HTMX request to `/teemad/` with the register's results, so
    # an opinion search made against that URL would come back as a table of
    # teemad. Two fragments on one address need two addresses.
    #
    # Never pushed into the address bar — the fragment is swapped into a page
    # whose own URL is `/teemad/`, and that is the URL a reader must keep
    # (docs/adr/0047).
    path("plokk/", workspace_views.embedded_block, name="embedded_block"),
    # «Registreeri saatmine» — an opinion file already on the Matter went out.
    # Matter-scoped like `create` rather than keyed on a submission, because
    # the whole point is that no submission exists yet: this is the act that
    # creates one, binds the exact file and marks it sent, in one transaction
    # over the existing services (docs/adr/0061).
    path("teema/<uuid:matter_id>/saadetud/", views.register_sent, name="register_sent"),
    # `Arvamuse märksõnad ja seosed` — the one surface that edits what a letter
    # argued about and which write-ups cover it. A route of its own rather than a
    # second panel on the send, because it changes neither the send nor the file
    # and must not be reachable from the act that does (docs/adr/0093).
    path("<uuid:pk>/andmed/", views.metadata, name="metadata"),
    path("<uuid:pk>/toend/", views.attach_evidence, name="attach_evidence"),
    path("<uuid:pk>/saada/", views.mark_sent, name="mark_sent"),
    path("<uuid:pk>/tagasi/", views.withdraw, name="withdraw"),
    # «Kustuta» — the audited correction of a mistaken
    # registration (owner decision J-05, r104).
    path("<uuid:pk>/ekslik/", views.void_registration, name="void_registration"),
]
