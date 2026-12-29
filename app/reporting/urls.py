"""Statistika routes.

Estonian paths, like the rest of the product. The two list routes sit under
`/statistika/` rather than beside the register because they exist to serve a
statistic's drill-through: `arvamused` is the product's only list of sent
Submissions, and `materjalid` its only list of historical file occurrences.
Everything that already has a surface — the register, the reconciliation queue,
Minu töö — is linked to rather than reimplemented (Stage-2E brief 39).
"""

from django.urls import path

from app.reporting import (
    board_views,
    classification_views,
    legacy_views,
    opinion_views,
    proposal_views,
    views,
)
from app.reporting.report_builder import views as report_views

urlpatterns = [
    # The first page since 2026-11-16: Koda's opinions, from Juristid's own
    # records. «Seis», the page it replaced there, opens it too since 2026-12-29.
    path("", opinion_views.dashboard, name="dashboard"),
    path("arvamused-valja/", opinion_views.opinion_rows, name="opinion_rows"),
    # The proposals a figure of «Koja ettepanekute arvestamine» counted (ADR 0264).
    path("ettepanekud/", proposal_views.proposal_rows, name="proposal_rows"),
    # One panel of the first page as a picture or a workbook (UX-005).
    path("joonis/<slug:key>.svg", opinion_views.chart_download, {"fmt": "svg"}, name="chart_svg"),
    path(
        "joonis/<slug:key>.xlsx", opinion_views.chart_download, {"fmt": "xlsx"}, name="chart_xlsx"
    ),
    # Confirming the proposed sender and Valdkond of each Teema (ADR 0215).
    path("liigitamine/", classification_views.review, name="classification"),
    path(
        "liigitamine/kinnita/", classification_views.accept_page, name="classification_accept_page"
    ),
    path("liigitamine/<uuid:pk>/", classification_views.decide, name="classification_decide"),
    # The board of «Minu statistika» (docs/adr/0281): its page is `matters:my_board`.
    path("toolaud/", board_views.moved, name="board"),
    path("toolaud/lisa/", board_views.add, name="board_add"),
    path("toolaud/soovitused/", board_views.suggestions, name="board_suggestions"),
    path("toolaud/soovitused/peida/", board_views.hide_suggestion, name="board_hide_suggestion"),
    path("toolaud/soovitused/uuesti/", board_views.show_suggestions, name="board_show_suggestions"),
    path("toolaud/periood/", board_views.set_period, name="board_period"),
    path("toolaud/reas/", board_views.set_row_size, name="board_row_size"),
    path("toolaud/<uuid:pk>/", board_views.tile_body, name="board_tile"),
    path("toolaud/<uuid:pk>/nimi/", board_views.rename, name="board_rename"),
    path("toolaud/<uuid:pk>/laius/", board_views.resize, name="board_resize"),
    path("toolaud/<uuid:pk>/koht/", board_views.move, name="board_move"),
    path("toolaud/<uuid:pk>/vaade/", board_views.show_view, name="board_view"),
    path("toolaud/<uuid:pk>/periood/", board_views.tile_period_view, name="board_tile_period"),
    path("toolaud/<uuid:pk>/eemalda/", board_views.remove, name="board_remove"),
    path("seis/", views.overview, name="overview"),
    path("teemad/", views.matters, name="matters"),
    path("tegevus/", views.activity, name="activity"),
    path("ajalooline/", views.historical_materials, name="historical"),
    path("andmekvaliteet/", views.data_quality, name="quality"),
    path("arvamused/", views.submissions_list, name="submissions"),
    path("materjalid/", views.materials_list, name="materials"),
    path("loend/", views.metric_rows, name="metric_rows"),
    path("definitsioonid/", views.definitions, name="definitions"),
    path("eksport/<slug:slug>.csv", views.export, name="export"),
    # One block's table (KO 17.12.2026).
    path("plokk/<slug:key>.csv", views.block_csv, name="block_csv"),
    path(
        "eksport/vana-excel.xlsx",
        legacy_views.export_legacy_xlsx,
        name="export_legacy_xlsx",
    ),
    # «Majanduspoliitika ülevaade» (docs/adr/0199): the composer, its preview
    # and refresh, the «Lisa teema» search, and the Word export.
    path("ulevaade/", report_views.composer, name="report_builder"),
    path("ulevaade/eelvaade/", report_views.preview, name="report_preview"),
    path("ulevaade/lisa/", report_views.search_topics, name="report_search"),
    path("ulevaade/laadi/", report_views.export, name="report_export"),
]
