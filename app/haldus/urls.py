"""Haldus: the shell's own routes and the verified administrator session's pages.

Mounted at `/haldus/` (namespace `haldus`). The older routes under the same
prefix stay where they are and keep their names: `/haldus/kasutajad/`
(`account_admin`), `/haldus/arendus/` (`core:development_status`),
`/haldus/ajaloo-ulevaatus/` and the opinion queues (`legacy_import`), and
`/haldus/klassifikaatorid/` (`reference_data`). Every pattern here is exact, so
none of them can shadow those.
"""

from django.urls import path

from app.accounts import admin_session_views
from app.haldus import (
    ai_helpers_views,
    ai_usage_views,
    data_sync_views,
    db_connections_views,
    export_views,
    failures_views,
    feedback_views,
    file_scan_views,
    letters_views,
    mcp_calls_views,
    onenote_holds,
    register_watch_views,
    software_views,
    status_views,
    version_update_views,
    views,
    waiting_views,
)

urlpatterns = [
    path("", views.index, name="index"),
    # -- Isiklikud seaded → Kuvamine (docs/adr/0221) --
    path("seaded/", views.settings_page, name="settings"),
    path("osakond/", views.osakond, name="osakond"),
    path("susteem/", views.susteem, name="susteem"),
    path("vead/", failures_views.failures_page, name="failures"),
    # -- Viirusekontroll: the background check of new files (docs/adr/0270) --
    path("viirusekontroll/", file_scan_views.file_scan_page, name="file_scan"),
    path("viirusekontroll/luliti/", file_scan_views.switch, name="file_scan_switch"),
    path("viirusekontroll/<uuid:pk>/", file_scan_views.decide, name="file_scan_decide"),
    # -- Eksport: everything as downloads (docs/adr/0268 §10) --
    path("eksport/", export_views.export_page, name="export"),
    path("eksport/<uuid:pk>/kustuta/", export_views.delete, name="export_delete"),
    path("eksport/<uuid:pk>/<str:name>", export_views.download, name="export_download"),
    # -- Versiooni uuendamine: an offered release and the press (docs/adr/0275) --
    path("versioon/", version_update_views.version_update_page, name="version_update"),
    path("versioon/avalda/", version_update_views.publish, name="version_publish"),
    path("versioon/vota-tagasi/", version_update_views.withdraw, name="version_withdraw"),
    path("versioon/<uuid:pk>/tuhista/", version_update_views.cancel, name="version_update_cancel"),
    # -- Tarkvara versioonid: components, versions, advisories (docs/adr/0256) --
    path("tarkvara/", software_views.software, name="software"),
    path("tarkvara/hinnang/", software_views.assessment_switch, name="software_assessment"),
    path(
        "tarkvara/hinnang/uus/",
        software_views.assessment_request,
        name="software_assessment_request",
    ),
    # -- Andmebaasi ühendused: PostgreSQL's connection log (docs/adr/0257) --
    path(
        "andmebaasi-uhendused/",
        db_connections_views.db_connections_page,
        name="db_connections",
    ),
    path("lovable/", views.lovable, name="lovable"),
    # -- Tagasiside: comments left on the pages, grouped by page type (docs/adr/0263) --
    path("tagasiside/", feedback_views.feedback_page, name="feedback"),
    path("tagasiside/laadi.zip", feedback_views.feedback_export, name="feedback_export"),
    # -- Ajaloolised kirjad: Postipoiss letters and their Teemad (docs/adr/0216) --
    path("ajaloolised-kirjad/", letters_views.letters, name="letters"),
    path("ajaloolised-kirjad/<uuid:pk>/", letters_views.decide, name="letters_decide"),
    path("lovable/kontrolli/", views.lovable_check, name="lovable_check"),
    # -- Registrite jälgimine: the nightly register watch's log (ADR 0217 §8) --
    path("registrid/", register_watch_views.runs, name="register_watch"),
    path("registrid/allikad/", register_watch_views.sources, name="register_watch_sources"),
    path("registrid/<uuid:pk>/", register_watch_views.run, name="register_watch_run"),
    # -- AI kasutus: the model's usage ledger (r98, docs/adr/0236) --
    path("oised-tsuklid/", status_views.nightly_history, name="nightly_history"),
    path("varskus/", status_views.freshness, name="freshness"),
    path("dokumentide-tootlus/", status_views.processing, name="processing"),
    path("ai-kasutus/", ai_usage_views.ai_usage, name="ai_usage"),
    path("ai-kasutus/csv/", ai_usage_views.ai_usage_csv, name="ai_usage_csv"),
    # -- AI abilised: the three helpers' test bed (docs/adr/0255) --
    path("ai-abilised/", ai_helpers_views.ai_helpers, name="ai_helpers"),
    path(
        "ai-abilised/valdkond/<uuid:pk>/",
        ai_helpers_views.decide_valdkond,
        name="ai_helpers_valdkond_decide",
    ),
    path(
        "ai-abilised/koda-utles/<uuid:pk>/",
        ai_helpers_views.decide_koda_said,
        name="ai_helpers_koda_said_decide",
    ),
    path(
        "ai-abilised/kusimustik/<uuid:pk>/",
        ai_helpers_views.decide_survey_match,
        name="ai_helpers_survey_match_decide",
    ),
    # -- Ootab otsust: every prepared suggestion waiting for a person (docs/adr/0283) --
    path("ootab-otsust/", waiting_views.waiting_list, name="waiting"),
    path("ootab-otsust/teemad/", waiting_views.teemad, name="waiting_teemad"),
    path("ootab-otsust/<str:kind>/kinnita/", waiting_views.confirm, name="waiting_confirm"),
    path("ootab-otsust/<str:kind>/<uuid:pk>/", waiting_views.row, name="waiting_row"),
    path("ai-abilised/<str:helper>/", ai_helpers_views.save, name="ai_helpers_save"),
    path("ai-abilised/<str:helper>/kaivita/", ai_helpers_views.run_now, name="ai_helpers_run"),
    # -- MCP päringud: the AI clients' tool calls (docs/adr/0252) --
    path("mcp-paringud/", mcp_calls_views.mcp_calls, name="mcp_calls"),
    # -- Andmete sünkroonimine (LS-C): Lovable and OneNote, requests for the host --
    path("andmete-sunkroonimine/", data_sync_views.overview, name="data_sync"),
    path("andmete-sunkroonimine/kontrolli/", data_sync_views.check, name="data_sync_check"),
    path("andmete-sunkroonimine/sunkrooni/", data_sync_views.sync_now, name="data_sync_now"),
    path(
        "andmete-sunkroonimine/erinevused/",
        data_sync_views.differences,
        name="data_sync_differences",
    ),
    path(
        "andmete-sunkroonimine/erinevused/otsusta/",
        data_sync_views.resolve,
        name="data_sync_resolve",
    ),
    path(
        "andmete-sunkroonimine/ootel-sulgemine/",
        data_sync_views.release_hold,
        name="data_sync_release_hold",
    ),
    path("andmete-sunkroonimine/ajalugu/", data_sync_views.history, name="data_sync_history"),
    path("andmete-sunkroonimine/nimed/", data_sync_views.owner_names, name="data_sync_names"),
    # -- Integratsioonid → OneNote: its own overview since UX-002 (docs/adr/0221) --
    path("andmete-sunkroonimine/onenote/", data_sync_views.onenote, name="onenote"),
    path(
        "andmete-sunkroonimine/onenote/kontrolli/",
        data_sync_views.onenote_verify,
        name="data_sync_onenote_verify",
    ),
    path(
        "andmete-sunkroonimine/onenote/impordi/",
        data_sync_views.onenote_import,
        name="data_sync_onenote_import",
    ),
    path("andmete-sunkroonimine/onenote/ootel/", onenote_holds.holds, name="onenote_holds"),
    # -- the verified administrator session (shared gate only, docs/adr/0186) --
    path("sisene/", admin_session_views.sign_in, name="sign_in"),
    path("sisene/kood/", admin_session_views.sign_in_code, name="sign_in_code"),
    path("sisene/seadista/", admin_session_views.enrol, name="enrol"),
    path("kinnita/", admin_session_views.reauthenticate, name="reauthenticate"),
    path("lopeta/", admin_session_views.sign_out, name="sign_out"),
]
