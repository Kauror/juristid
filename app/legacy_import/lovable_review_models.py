"""A night's derived comparison, stored once by the night (audit PERF-03).

`lovable_review.nightly_history` used to load two whole stored readings (the
night's and its baseline's, ~600 KB of JSON each at production scale) on every
view, verify both and walk every topic, in every worker. What it derives from
them never changes: a stored reading is written once and only ever deleted by
retention. So the scheduled run's own step (`manage.py lovable_sync run
--trigger scheduled`) works it out once (`lovable_review.persist_night_derivations`)
and the pages read the row.

Additive and rollback-safe by construction (migration
``legacy_import.0035_lovable_night_derivation``): one new table, no foreign key.
The two readings are named by plain columns (primary key and digest), never by a
`ForeignKey`, so a release that does not know this table (r102) deletes a
snapshot exactly as before — a database-level reference without ``ON DELETE``
would make that delete fail. A row whose reading is gone is never read (its key
names the reading's primary key and digest) and is deleted by the next night's
writer, so derived values never outlive the reading's retention under this
release.
"""

from __future__ import annotations

from django.db import models


class LovableNightDerivation(models.Model):
    """What one scheduled night's reading says against its baseline's.

    ``key`` names both readings by primary key and digest
    (`lovable_review.derivation_key`): a different baseline, or a reading
    stored again, is a different key — never a stale answer for the new one.
    Derived business values (a field's value before and after) live here only
    while both readings do."""

    key = models.CharField(max_length=220, unique=True)
    #: The night's stored reading (`LovableSyncSnapshot`), by value only.
    snapshot_id = models.UUIDField(db_index=True)
    snapshot_sha256 = models.CharField(max_length=64)
    #: The baseline's reading, when the night had one.
    baseline_snapshot_id = models.UUIDField(null=True, blank=True, db_index=True)
    baseline_sha256 = models.CharField(max_length=64, blank=True)
    #: Whether each reading verified (`lovable_source.verify_snapshot`);
    #: ``baseline_verified`` is None without a baseline.
    verified = models.BooleanField()
    baseline_verified = models.BooleanField(null=True, blank=True)
    #: `lovable_review.NightDelta` as JSON, when both verified: topic id →
    #: ``[old_present, new_present, renumbered | None, [[field, was, now], …]]``.
    changes = models.JSONField(null=True, blank=True)
    #: Every topic id the later reading holds (sorted).
    after_ids = models.JSONField(null=True, blank=True)
    derived_at = models.DateTimeField()

    class Meta:
        verbose_name = "Lovable'i öö võrdlus"
        ordering = ["-derived_at"]

    def __str__(self) -> str:
        return f"night derivation {self.key}"
