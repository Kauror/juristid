"""What the export carries, what it leaves out, and why (docs/adr/0268).

Every model in the project is named here, in exactly one place: part of a Teema
(`TEEMA_GROUPS`), a table of its own (`TABLE_ONLY`, `OTHER_TABLES`), or left out
with a reason (`LEFT_OUT`). Nothing leaves because nobody thought about it: a
model added later is not exported, fails tests/test_data_export_catalogue.py,
and makes an export incomplete, until somebody has read its columns and put it
in one of them.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from django.apps import apps

from app.matters.deletion import (
    TOMBSTONE_BLANKED_FIELDS,
    TOMBSTONE_EMPTIED_LISTS,
    TOMBSTONE_TITLE,
)

ACCESS = "ligipääsu- ja sisselogimisandmed"
PRIVATE = "inimese isiklikud märkmed ja seaded"
REBUILT = "otsinguindeks ja muud failidest või kirjetest uuesti arvutatavad andmed"
SYSTEM = "rakenduse enda tööjäljed, mitte teemade andmed"

LEFT_OUT: dict[str, str] = {
    # Passwords, one-time codes, tokens, sessions, addresses people signed in from.
    "admin.LogEntry": ACCESS,
    "auth.Group": ACCESS,
    "auth.Group_permissions": ACCESS,
    "auth.Permission": ACCESS,
    "sessions.Session": ACCESS,
    "accounts.User_groups": ACCESS,
    "accounts.User_user_permissions": ACCESS,
    "accounts.BreakGlassGrant": ACCESS,
    "accounts.SharedGateThrottle": ACCESS,
    "accounts.AccountCredentialToken": ACCESS,
    "accounts.TotpDevice": ACCESS,
    "accounts.RecoveryCode": ACCESS,
    "accounts.TrustedSignInSource": ACCESS,
    "accounts.AuthenticationThrottle": ACCESS,
    "audit.SecurityAuditEvent": ACCESS,
    "mcp_access.McpAccessGrant": ACCESS,
    "mcp_access.McpAuthenticator": ACCESS,
    "mcp_access.McpEnrolmentLink": ACCESS,
    "mcp_access.McpAuthorizationCode": ACCESS,
    "mcp_access.McpToken": ACCESS,
    "mcp_access.McpAuthorizeThrottle": ACCESS,
    "mcp_access.McpAccessEvent": ACCESS,
    "mcp_writes.McpWriteProposal": ACCESS,
    "mcp_writes.McpWriteApproval": ACCESS,
    "mcp_writes.McpWriteEvent": ACCESS,
    "mcp_writes.McpWriteCounter": ACCESS,
    "mcp_writes.McpToolCall": ACCESS,
    # «Is not exported», say both models: nobody but their author reads them.
    "matters.MatterPersonalNote": PRIVATE,
    "matters.PersonalScratchpad": PRIVATE,
    "matters.SavedRegisterView": PRIVATE,
    "matters.MatterAssignmentNotice": PRIVATE,
    "accounts.DisclosurePreference": PRIVATE,
    "accounts.ChartViewPreference": PRIVATE,
    "accounts.PersonalPreference": PRIVATE,
    "notifications.PersonalReminder": PRIVATE,
    "notifications.DeadlineNotification": PRIVATE,
    "notifications.NotificationPreference": PRIVATE,
    "notifications.NotificationSettings": PRIVATE,
    "notifications.CommencementReminderPersonalState": PRIVATE,
    "register_watch.CandidateNotice": PRIVATE,
    "register_watch.RegisterAlert": PRIVATE,
    "register_watch.RegisterNoteSeen": PRIVATE,
    "ai_helpers.PositionSeen": PRIVATE,
    "register_watch.RegisterNotice": PRIVATE,
    "stats_chat.Question": PRIVATE,
    # «Minu statistika töölaud» (docs/adr/0281): one person's own board.
    "reporting.BoardTile": PRIVATE,
    "reporting.BoardSettings": PRIVATE,
    "search.SearchDocument": REBUILT,
    "search.SearchGeneration": REBUILT,
    "search.SearchRebuildDebt": REBUILT,
    "legacy_import.OpinionArchiveSearchDocument": REBUILT,
    "legacy_import.CurrentRegisterState": REBUILT,
    "contenttypes.ContentType": SYSTEM,
    "core.InstanceMark": SYSTEM,
    "core.NightlyStepRecord": SYSTEM,
    "core.RecordedFailure": SYSTEM,
    "matters.MatterSaveOnce": SYSTEM,
    # A form nobody has saved yet; swept when it expires.
    "matters.MatterIntakeSession": SYSTEM,
    "matters.MatterIntakeFile": SYSTEM,
    "legacy_import.DataSyncRequest": SYSTEM,
    "legacy_import.DataSyncRunnerBeat": SYSTEM,
    "register_watch.CandidateAudience": SYSTEM,
    "register_watch.RegisterState": SYSTEM,
    "riigikogu.ApiCall": SYSTEM,
    "ai_usage.AiOperation": SYSTEM,
    "ai_usage.AiAttempt": SYSTEM,
    "ai_usage.AiPrice": SYSTEM,
    "ai_usage.AiFxRate": SYSTEM,
    "ai_usage.AiLedgerGap": SYSTEM,
    "ai_helpers.HelperSwitch": SYSTEM,
    "ai_helpers.HelperSwitch_matters": SYSTEM,
    "ai_helpers.HelperSwitch_owners": SYSTEM,
    "ai_helpers.HelperSwitch_bills": SYSTEM,
    "ai_helpers.HelperSwitchChange": SYSTEM,
    "software_updates.WatchReading": SYSTEM,
    "software_updates.AssessmentSetting": SYSTEM,
    # The background virus check (docs/adr/0270).
    "documents.FileScan": SYSTEM,
    "documents.FileScannerControl": SYSTEM,
    "software_updates.Assessment": SYSTEM,
    # Who asked for an export on Haldus → Eksport, and what came of it.
    "data_export.ExportRequest": SYSTEM,
    # What the server's updater offers, and who asked for it.
    "version_update.UpdaterReport": SYSTEM,
    "version_update.UpdateRequest": SYSTEM,
    "version_update.PublishingOffer": SYSTEM,
    "version_update.Publication": SYSTEM,
    "stats_chat.ChatSettings": SYSTEM,
    "stats_chat.ChatSettings_people": SYSTEM,
    "stats_chat.ChatSettingsChange": SYSTEM,
    # Comments about Juristid's own pages, not about anybody's Teema.
    "feedback.PageComment": SYSTEM,
}

#: Where only the named columns may leave. An allow-list, so a column added to
#: the account model later stays inside until somebody names it here.
ONLY_FIELDS: dict[str, tuple[str, ...]] = {
    "accounts.User": ("id", "display_name", "email", "role", "is_active", "created_at"),
}

#: Rows of several megabytes: fetched one at a time.
LARGE_ROWS = frozenset(
    {
        "legacy_import.LovableSyncSnapshot",
        "legacy_import.LovableObservationSnapshot",
        "legacy_import.LovableInventoryRun",
        "legacy_import.LovableNightDerivation",
    }
)


@dataclass(frozen=True)
class Group:
    """One kind of record in `teema.json`: its key, its model, its way to the Teema."""

    key: str
    model_label: str
    paths: tuple[str, ...] = ("matter",)

    @property
    def model(self) -> Any:
        return apps.get_model(self.model_label)


TEEMA_GROUPS: tuple[Group, ...] = (
    Group("saatjad", "matters.MatterSourceOrganisation"),
    Group("valdkonnad", "matters.Matter_policy_areas"),
    Group("oigusaktid", "matters.Matter_legal_instruments"),
    Group("kaasvastutajad", "matters.Matter_collaborators"),
    Group("sildid", "matters.TagAssignment"),
    Group("etapid", "matters.MatterStageEpisode"),
    Group("arvamuse_tahtajad", "matters.MatterResponseDeadline"),
    Group("arvamused", "submissions.Submission"),
    Group("arvamuste_saajad", "submissions.SubmissionRecipient", ("submission__matter",)),
    Group(
        "arvamuste_kaasesitajad", "submissions.SubmissionJointSubmitter", ("submission__matter",)
    ),
    Group("arvamuste_sildid", "submissions.SubmissionTagAssignment", ("submission__matter",)),
    Group("arvamuste_failid", "submissions.SubmissionSentFile", ("submission__matter",)),
    Group(
        "arvamuste_ylevaated", "submissions.SubmissionWebsiteOverviewLink", ("submission__matter",)
    ),
    Group("arvamuste_jarelkontrollid", "workflow.OpinionFollowUp", ("submission__matter",)),
    Group("arvamuste_read", "ai_helpers.OpinionLine", ("submission__matter",)),
    Group("ettepanekud", "ai_helpers.KodaProposal"),
    Group("ettepanekute_tulemused", "ai_helpers.ProposalOutcome", ("proposal__matter",)),
    Group("lovable_arvamuse_seis", "legacy_import.LovableOpinionOutcome"),
    Group("arvamuste_autorid", "legacy_import.ImportedOpinionCredit"),
    Group("sissekanded", "matters.Entry"),
    Group("sissekannete_varasemad_sonastused", "matters.EntryRevision", ("entry__matter",)),
    Group("kaasamised", "matters.MatterEngagement"),
    Group("kaasamiste_kysitlused", "matters.EngagementSurveyStat", ("engagement__matter",)),
    Group("ylevaated", "matters.MatterWebsiteOverview"),
    Group("valised_seisukohad", "matters.MatterExternalPosition"),
    Group("menetluse_arengud", "matters.MatterProceduralDevelopment"),
    Group("menetluse_lingid", "matters.MatterProceduralLink"),
    Group("menetluse_sammud", "matters.MatterTimelineStep"),
    Group("jargmised_tegevused", "workflow.NextAction"),
    Group("tooplaan", "workflow.MatterPlanStep"),
    Group("olulised_tahtajad", "intelligence.MatterImportantDate"),
    Group("joustumised", "intelligence.MatterEffectiveDate"),
    Group("toovoidud", "intelligence.MatterWorkVictory"),
    Group("dokumendid", "documents.Document"),
    Group("dokumentide_versioonid", "documents.DocumentVersion", ("document__matter",)),
    Group("dokumentide_seosed", "documents.DocumentLink", ("document__matter",)),
    Group(
        "e_kirjade_manused",
        "documents.EmailAttachmentLink",
        ("parent_version__document__matter",),
    ),
    Group("postipoisi_sidumised", "legacy_import.PostipoissPairing"),
    Group("arhiivikirjade_seosed", "legacy_import.OpinionArchiveMatterLink"),
    Group("taustmaterjalid", "related_materials.MatterBackgroundMaterial"),
    Group("onenote_seosed", "legacy_import.MatterSourcePage"),
    Group("seotud_teemad", "related_materials.MatterRelation", ("matter_a", "matter_b")),
    Group("muu_too_aastad", "other_work.OtherWorkYear"),
    Group("muu_too_read", "other_work.OtherWorkRow"),
    Group("muu_too_failid", "other_work.OtherWorkFile", ("row__matter",)),
    Group("algsed_registriread", "legacy_import.MatterSourceReference"),
    Group("jalgitavad_allikad", "register_watch.WatchTarget"),
    Group("registritest_leitud", "register_watch.WatchFinding"),
    Group("ajalugu", "audit.ChangeEvent"),
)

#: Keyed to a Teema, and written to `andmed/` only: how an import or a nightly
#: job arrived at something, not something the Teema says.
TABLE_ONLY = frozenset(
    {
        "legacy_import.ImportRowLedger",
        "legacy_import.LovableObservedChange",
        "legacy_import.LovableSyncState",
        "legacy_import.LovableSyncMembership",
        "legacy_import.LovableSyncRetirement",
        "legacy_import.LovableSyncBaselineArchive",
        "legacy_import.LovableSyncNewTopic",
        "legacy_import.LovableFieldError",
        "legacy_import.OpinionMatchCandidate",
        "legacy_import.HistoricalMatchCandidate",
        "legacy_import.RegisterEngagementImport",
        "legacy_import.ExcelPilotImport",
        "legacy_import.EvidencePilotRecord",
        "reporting.OperationalMatterSnapshot",
        "reporting.ClassificationSuggestion",
        "related_materials.RelatedSuggestionDismissal",
        "register_watch.TopicCandidate",
        "register_watch.AgendaItem",
        "ai_helpers.ValdkondProposal",
        "ai_helpers.FindingDecision",
        "ai_helpers.PastPositions",
        "ai_helpers.NewsMatch_matters",
        "ai_helpers.SuggestionChange",
        "ai_helpers.UnsureMark",
        # An AI's search words for an opinion: shown nowhere and made again from its text.
        "submissions.OpinionSubjects",
    }
)

#: Not keyed to a Teema directly: the vocabularies, the archive, what the
#: registers and the synchronisation said. No column of any of them holds a
#: secret (read 23.12.2026); look before adding one.
OTHER_TABLES = frozenset(
    {
        "accounts.User",
        "ai_helpers.AddresseeFill",
        "ai_helpers.AddresseeFill_organisations",
        "ai_helpers.NewsMatch",
        "ai_helpers.OpinionListing",
        "ai_helpers.ProposalChange",
        "ai_helpers.StageCheck",
        "ai_helpers.SurveyMatch",
        "documents.DocumentDerivative",
        "documents.DocumentTextFragment",
        "legacy_import.ImportBatch",
        "legacy_import.LegacySourcePage",
        "legacy_import.LegacySourceResource",
        "legacy_import.LegacySourceResourceImport",
        "legacy_import.LovableAuditCursor",
        "legacy_import.LovableInventoryDecision",
        "legacy_import.LovableInventoryRun",
        "legacy_import.LovableNightDerivation",
        "legacy_import.LovableObservationRun",
        "legacy_import.LovableObservationSnapshot",
        "legacy_import.LovableOwnerAlias",
        "legacy_import.LovableParityReport",
        "legacy_import.LovableRetentionRun",
        "legacy_import.LovableSourceEvent",
        "legacy_import.LovableSourceEventField",
        "legacy_import.LovableSyncCohort",
        "legacy_import.LovableSyncControl",
        "legacy_import.LovableSyncDecision",
        "legacy_import.LovableSyncRun",
        "legacy_import.LovableSyncSnapshot",
        "legacy_import.OneNoteCoverageMark",
        "legacy_import.OneNoteHoldDecision",
        "legacy_import.OneNotePageRevision",
        "legacy_import.OneNoteResourceRevision",
        "legacy_import.OpinionArchiveBatch",
        "legacy_import.OpinionArchiveBinary",
        "legacy_import.OpinionArchiveItem",
        "legacy_import.OpinionArchiveMetadata",
        "legacy_import.OpinionArchiveText",
        "legacy_import.OpinionSubmissionImport",
        "legacy_import.PostipoissLetter",
        "legacy_import.PostipoissLetterFile",
        "matters.Matter",
        "matters.MatterReferenceSequence",
        "matters.NativeMatterReferenceSequence",
        "notifications.CommencementReminder",
        "organisations.Organisation",
        "organisations.OrganisationAlias",
        "register_watch.CandidateItem",
        "register_watch.GovernmentAgenda",
        "register_watch.GovernmentAgendaCheck",
        "register_watch.GovernmentAgendaRevision",
        "register_watch.SweepRun",
        "register_watch.WatchRun",
        "riigikogu.Analysis",
        "riigikogu.Bill",
        "riigikogu.CommitteeAgendaItem",
        "riigikogu.DocumentChange",
        "riigikogu.ExternalDeadline",
        "riigikogu.Invitation",
        "riigikogu.ParliamentDocument",
        "riigikogu.StageRun",
        "riigikogu.StenogramMention",
        "taxonomy.LegalInstrumentType",
        "taxonomy.PolicyArea",
        "taxonomy.Tag",
        "taxonomy.TagAlias",
        "workflow.LegacyStatusMapping",
        "workflow.StageVocabulary",
    }
)


#: Rows a permanently deleted Teema leaves behind (docs/adr/0165 §5): other rows point at
#: them, so they are in the tables, without the text named here. By model: the way to
#: the Teema's own columns, and what each text column says instead.
DELETED_TEEMA_ROWS: dict[str, tuple[str, dict[str, Any]]] = {
    "matters.Matter": (
        "",
        {
            "title": TOMBSTONE_TITLE,
            **dict.fromkeys(TOMBSTONE_BLANKED_FIELDS, ""),
            **{name: [] for name in TOMBSTONE_EMPTIED_LISTS},
        },
    ),
    "matters.EntryRevision": ("entry__matter__", {"body": "", "url": ""}),
    "audit.ChangeEvent": ("matter__", {"summary": "", "payload": {}}),
    "legacy_import.ImportRowLedger": (
        "matter__",
        {"proposed_record_mode_reason": "", "note": ""},
    ),
    "legacy_import.EvidencePilotRecord": ("matter__", {"evidence": {}}),
}


def all_models() -> tuple[Any, ...]:
    """Every table, the automatic many-to-many ones included, in a stable order."""
    return tuple(
        sorted(apps.get_models(include_auto_created=True), key=lambda model: model._meta.label)
    )


#: Every model that leaves, by name.
EXPORTED = frozenset(group.model_label for group in TEEMA_GROUPS) | TABLE_ONLY | OTHER_TABLES


def exported_models() -> tuple[Any, ...]:
    return tuple(model for model in all_models() if model._meta.label in EXPORTED)


def undecided_models() -> tuple[str, ...]:
    """Models nobody has placed: they stay inside, and the check says so."""
    return tuple(
        model._meta.label
        for model in all_models()
        if model._meta.label not in EXPORTED and model._meta.label not in LEFT_OUT
    )


def exported_fields(model: Any) -> tuple[Any, ...]:
    """The columns of `model` that leave, in the model's own order."""
    allowed = ONLY_FIELDS.get(model._meta.label)
    return tuple(
        field for field in model._meta.concrete_fields if allowed is None or field.name in allowed
    )


def keys_to_a_teema(model: Any) -> Iterator[str]:
    """The names of `model`'s own keys to a Teema."""
    for field in model._meta.concrete_fields:
        if field.is_relation and field.related_model._meta.label == "matters.Matter":
            yield field.name
