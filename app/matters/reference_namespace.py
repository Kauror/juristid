"""Which namespace a new Teema's number comes from (docs/adr/0241, owner 2026-11-30).

**Numbering authority is not creation authority.** While Lovable is the source
of the register it numbers its own topics ``YYYY_N``: its next topic is
``2026_<n+1>``, and Juristid's ``MatterReferenceSequence`` is pushed to every
number the register holds (`matter_create_services.reserve_matter_reference`). A Teema
created here then must not take a number from that sequence — it would be the
number Lovable gives its next topic, and the night would refuse that topic as
``REFERENCE_TAKEN`` (`lovable_sync._reference_hold`; it happened with
``2026_241``, docs/adr/0203). The 29.11 answer was to refuse native creation;
the owner's decision of 2026-11-30 supersedes it: Teemad are created here as
before, and while Lovable holds the numbering they are numbered in **Juristid's
own namespace** — «J-2026-001», `Matter.native_reference_year` /
`native_reference_number`, `NativeMatterReferenceSequence` — which never
consumes, advances or blocks Lovable's ``YYYY_N``.

**When Lovable holds the numbering.** From the moment a Lovable register is
established here until the explicit final cutover — in APPLY, in COMPARE *and*
in OFF (a pause does not hand the numbering back: the numbers Lovable gives
meanwhile still arrive when the synchronisation resumes). «Established» is a
control row that follows Lovable or has ever run. An installation without a
Lovable register, and every installation after final cutover, numbers natively
created Teemad in the familiar ``YYYY_N`` sequence: Juristid is then the one
authority, and the sequence already stands beyond every number Lovable gave.

**What is not touched.** A creation that brings its source's own number never
allocates one: the synchronisation and every importer create through
`matter_create_services.create_imported_matter` (``assign_reference=False``). Existing
Teemad keep their references.
"""

from __future__ import annotations


def lovable_numbers_the_register() -> bool:
    """Whether Lovable holds the ``YYYY_N`` numbering now. One indexed read.

    True while a Lovable register is established and not cut over: the control
    row follows Lovable (COMPARE, APPLY), or it is OFF but the synchronisation
    has run here (a pause, not a fresh install).
    """
    from django.db.models import Exists, Q

    from app.legacy_import.lovable_sync_models import LovableSyncControl, LovableSyncRun
    from app.matters.source_ownership import FOLLOWING_MODES

    return (
        LovableSyncControl.objects.filter(pk=1, cut_over=False)
        .filter(Q(mode__in=FOLLOWING_MODES) | Exists(LovableSyncRun.objects.all()))
        .exists()
    )
