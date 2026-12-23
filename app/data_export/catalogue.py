"""What the export carries, what it leaves out, and why (docs/adr/0268).

Every model in the project is in exactly one place here: written as a table, or
in `LEFT_OUT` with a reason. A model added later is *exported* until somebody
writes a reason for leaving it out, and a model with a direct key to a Teema has
to be put either in `TEEMA_GROUPS` or in `TABLE_ONLY`
(tests/test_data_export_catalogue.py). Nothing can fall between.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from django.apps import apps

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
    "register_watch.RegisterNotice": PRIVATE,
    "stats_chat.Question": PRIVATE,
    "search.SearchDocument": REBUILT,
    "search.SearchGeneration": REBUILT,
    "search.SearchRebuildDebt": REBUILT,
    "legacy_import.OpinionArchiveSearchDocument": REBUILT,
    "legacy_import.CurrentRegisterState": REBUILT,
    "contenttypes.ContentType": SYSTEM,
    "core.NightlyStepRecord": SYSTEM,
    "matters.MatterSaveOnce": SYSTEM,
    # A form nobody has saved yet; swept when it expires.
    "matters.MatterIntakeSession": SYSTEM,
    "matters.MatterIntakeFile": SYSTEM,
    "legacy_import.DataSyncRequest": SYSTEM,
    "legacy_import.DataSyncRunnerBeat": SYSTEM,
    "register_watch.CandidateAudience": SYSTEM,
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
    "software_updates.Assessment": SYSTEM,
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
    }
)


def all_models() -> tuple[Any, ...]:
    """Every table, the automatic many-to-many ones included, in a stable order."""
    return tuple(
        sorted(apps.get_models(include_auto_created=True), key=lambda model: model._meta.label)
    )


def exported_models() -> tuple[Any, ...]:
    return tuple(model for model in all_models() if model._meta.label not in LEFT_OUT)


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
