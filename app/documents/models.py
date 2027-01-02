"""Document metadata is canonical in PostgreSQL; bytes live elsewhere.

``Document`` is the logical artefact and its role. ``DocumentVersion`` is one
exact immutable binary with a checksum and provenance. A logical document may
simultaneously carry a mutable SharePoint working reference and immutable
evidence versions, and the two are never presented as the same thing
(master specification 15.1–15.3).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from app.core.authorization import apply as apply_scope
from app.core.authorization import (
    effective_visibility_expression,
    scope_for_user,
)
from app.core.derived_visibility import document_visibility_q
from app.core.enums import Visibility
from app.core.models import (
    BaseModel,
    RemovableQuerySet,
    RemovableRecord,
    VisibilityInheritingModel,
)
from app.documents.enums import (
    DocumentRole,
    ExtractionState,
    MalwareScanState,
    RetentionClass,
)
from app.documents.limits import WORKING_DOCUMENT_URL_MAX_LENGTH


class DocumentQuerySet(RemovableQuerySet):
    def visible_to(self, user: object | None) -> DocumentQuerySet:
        """The documents this reader may be shown — and none taken off the file.

        A document removed as a mistaken upload (docs/adr/0120) is filtered here,
        at the same chokepoint and for the same reason as every other removable
        record (docs/adr/0102 §3): Dokumendid, the tab count, the files under a
        `Teema käik` row, the product's download routes and every count all
        read through this, so none of them needs a filter of its own. The row,
        its versions and their bytes stay for the plain manager — the evidence
        integrity checks and a Matter's deletion plan read through that.

        **A reply's file is never more visible than the round the reply
        answers** (docs/adr/0162): the file of a reply to a restricted
        `Kaasamine` is hidden from the readers the round excludes, read live
        through its `DocumentLink`, so a file captured before replies inherited
        the round's restriction is covered without rewriting it.
        """
        scoped = apply_scope(self, document_visibility_q(scope_for_user(user)))
        return scoped.live()

    def removed_for(self, user: object | None) -> DocumentQuerySet:
        """Files taken off the Matter that this reader could open until then."""
        scoped = apply_scope(self, document_visibility_q(scope_for_user(user)))
        return scoped.filter(removed_at__isnull=False)

    def with_effective_visibility(self) -> DocumentQuerySet:
        """Annotate the derived visibility so lists do not query per row."""
        return self.annotate(derived_visibility=effective_visibility_expression())


class Document(VisibilityInheritingModel, RemovableRecord):
    matter = models.ForeignKey(
        "matters.Matter",
        on_delete=models.PROTECT,
        related_name="documents",
        verbose_name="teema",
    )
    role = models.CharField(
        max_length=32,
        choices=DocumentRole.choices,
        default=DocumentRole.OTHER,
        db_index=True,
        verbose_name="roll",
    )
    title = models.CharField(max_length=400, verbose_name="pealkiri")
    current_version = models.ForeignKey(
        "documents.DocumentVersion",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="kehtiv tõendiversioon",
    )

    # -- optional mutable working document (never evidence) ----------------
    sharepoint_site_id = models.CharField(max_length=200, blank=True)
    sharepoint_drive_id = models.CharField(max_length=200, blank=True)
    sharepoint_item_id = models.CharField(max_length=200, blank=True)
    # Long enough for an address SharePoint really issues, and a refusal rather
    # than a truncation past it (app/documents/limits.py).
    sharepoint_web_url = models.URLField(max_length=WORKING_DOCUMENT_URL_MAX_LENGTH, blank=True)
    sharepoint_etag = models.CharField(max_length=200, blank=True)
    sharepoint_observed_at = models.DateTimeField(null=True, blank=True)

    # -- retention --------------------------------------------------------
    retention_class = models.CharField(
        max_length=32,
        choices=RetentionClass.choices,
        default=RetentionClass.UNCLASSIFIED,
        verbose_name="säilitusklass",
    )
    legal_hold = models.BooleanField(default=False, verbose_name="õiguslik säilituskohustus")
    legal_hold_reason = models.TextField(blank=True, verbose_name="säilituskohustuse põhjus")
    legal_hold_set_at = models.DateTimeField(null=True, blank=True)
    legal_hold_set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="legal_holds_set",
    )

    provenance_note = models.TextField(blank=True, verbose_name="päritolu märkus")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="created_documents",
    )

    objects = DocumentQuerySet.as_manager()

    #: The scoping rule `app.core.authorization.child_scope_q` reads, so a
    #: document event in Teema käik / Muudatused follows `visible_to` exactly
    #: (docs/adr/0162).
    visibility_rule = staticmethod(document_visibility_q)

    class Meta:
        verbose_name = "dokument"
        verbose_name_plural = "dokumendid"
        ordering = ["-created_at"]
        constraints = [
            # The override participates in every authorization decision, so the
            # database refuses a value the authorization code cannot interpret.
            models.CheckConstraint(
                condition=models.Q(
                    visibility_override__in=["", Visibility.NORMAL, Visibility.RESTRICTED]
                ),
                name="documents_visibility_override_vocabulary",
            ),
        ]
        indexes = [
            models.Index(fields=["matter", "role"], name="documents_matter_role"),
        ]

    def __str__(self) -> str:
        return self.title

    def parent_visibility(self) -> str:
        return self.matter.visibility

    @property
    def has_working_document(self) -> bool:
        return bool(self.sharepoint_item_id)

    @property
    def has_evidence(self) -> bool:
        return self.current_version_id is not None


class DocumentVersion(BaseModel):
    """One exact binary. Bytes never change; a correction is a new version."""

    document = models.ForeignKey(
        Document,
        on_delete=models.PROTECT,
        related_name="versions",
        verbose_name="dokument",
    )
    version_number = models.PositiveIntegerField(verbose_name="versioon")

    storage_key = models.CharField(max_length=500, verbose_name="hoidla võti")
    original_filename = models.CharField(max_length=400, verbose_name="algne failinimi")
    mime_type = models.CharField(max_length=200, verbose_name="MIME tüüp")
    size_bytes = models.BigIntegerField(verbose_name="suurus baitides")
    sha256 = models.CharField(max_length=64, db_index=True, verbose_name="SHA-256")

    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="uploaded_document_versions",
    )
    acquired_at = models.DateTimeField(verbose_name="saadi")

    # Where this exact binary came from. Kept verbatim.
    source_path = models.TextField(blank=True)
    source_url = models.URLField(max_length=1000, blank=True)
    source_identifier = models.CharField(max_length=400, blank=True)
    sharepoint_item_version = models.CharField(max_length=200, blank=True)

    # Dead since docs/adr/0072. Nothing writes it, nothing reads it, and no
    # gate stands on it; it is kept because dropping a column from a
    # 19 000-row production table is a destructive migration performed for
    # neatness. See `MalwareScanState` for the full note.
    malware_scan_state = models.CharField(
        max_length=32,
        choices=MalwareScanState.choices,
        default=MalwareScanState.PENDING,
        verbose_name="pahavarakontroll",
    )
    extraction_state = models.CharField(
        max_length=32,
        choices=ExtractionState.choices,
        default=ExtractionState.PENDING,
        db_index=True,
        verbose_name="teksti eraldamine",
    )
    # When a worker claimed this row. A worker that dies mid-parse leaves
    # PROCESSING behind forever unless somebody can tell a claim that is running
    # from one that is abandoned, and the only honest difference between them is
    # how long it has been. Cleared on every terminal outcome.
    extraction_claimed_at = models.DateTimeField(
        null=True, blank=True, verbose_name="töötlemine algas"
    )
    # Why a version is FAILED or NOT_APPLICABLE, in words an operator can act
    # on. A failed parse writes a derivative row carrying the detail; a version
    # that no parser handles has no derivative at all, and this is where its
    # reason lives. On a PENDING row it can hold one mark of the night's reader,
    # on no product page: `extraction.orchestrator.PUT_BACK_MARK`.
    extraction_note = models.CharField(max_length=300, blank=True, verbose_name="eraldamise märkus")
    # How many times a worker has claimed this row since it was last asked for.
    # A file that kills the worker outright (out of memory, a segfault in a
    # native parser) never reaches a terminal write, so its stale claim would
    # otherwise be re-taken — and the worker killed again — for ever. Bounded
    # by EXTRACTION_MAX_ATTEMPTS, after which the claim settles it FAILED
    # instead (AUD-045).
    extraction_attempts = models.PositiveSmallIntegerField(
        default=0, db_default=0, verbose_name="töötlemiskatseid"
    )

    #: A version has no visibility of its own: it is its document's. Read by
    #: `child_scope_q` for `EVIDENCE_VERSION_ADDED`, so that event follows
    #: `Document.visible_to` exactly, the derived-record half included
    #: (docs/adr/0162).
    visibility_rule = staticmethod(lambda scope: document_visibility_q(scope, prefix="document__"))

    class Meta:
        verbose_name = "dokumendi versioon"
        verbose_name_plural = "dokumendi versioonid"
        ordering = ["document", "version_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["document", "version_number"],
                name="documents_unique_version_per_document",
            ),
            models.CheckConstraint(
                condition=models.Q(sha256__regex=r"^[0-9a-f]{64}$"),
                name="documents_sha256_is_lowercase_hex",
            ),
            models.CheckConstraint(
                condition=models.Q(size_bytes__gte=0),
                name="documents_size_not_negative",
            ),
            # Two versions may never address the same stored object.
            models.UniqueConstraint(
                fields=["storage_key"],
                name="documents_unique_storage_key",
            ),
            # A state outside the list is never read, and nothing would say so.
            models.CheckConstraint(
                condition=models.Q(extraction_state__in=ExtractionState.values),
                name="documents_extraction_state_vocabulary",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.original_filename} v{self.version_number}"


# Derived content lives in its own module because it obeys the opposite rule to
# everything above: it may be deleted at will. Imported here so Django's app
# registry finds the models — splitting the file is a readability decision, not
# a second app (docs/adr/0014).
from app.documents.derivatives import (  # noqa: E402
    AttachmentDisposition,
    DocumentDerivative,
    DocumentTextFragment,
    EmailAttachmentLink,
)

# The explicit relationship between one document and the exact business record
# it supports. Its own module for the same readability reason `derivatives` has
# one, and imported here so the app registry finds it (docs/adr/0075 §6).
from app.documents.links import DocumentLink, DocumentLinkQuerySet  # noqa: E402
from app.documents.loose_models import LooseFile  # noqa: E402
from app.documents.scan_models import FileScan, FileScannerControl  # noqa: E402

__all__ = [
    "AttachmentDisposition",
    "Document",
    "DocumentDerivative",
    "DocumentLink",
    "DocumentLinkQuerySet",
    "DocumentTextFragment",
    "DocumentVersion",
    "EmailAttachmentLink",
    "FileScan",
    "FileScannerControl",
    "LooseFile",
]
