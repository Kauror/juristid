"""Who may give a new Teema its number: the temporary source-authority guard.

**The collision this stops** (audit PROD-02, docs/adr/0241). While the nightly
synchronisation follows Lovable, Lovable numbers the department's Teemad: its
next topic is ``2026_<n+1>``, and Juristid's reference sequence is pushed to
every number the register holds (`reserve_matter_reference`). A Teema created
natively here allocates the next number from that same sequence — which is the
number Lovable gives its next topic — and the night then refuses that topic as
``REFERENCE_TAKEN`` (`lovable_sync._reference_hold`). It happened with
``2026_241`` (docs/adr/0203). So while Lovable is the source, a new Teema is
created in Lovable and arrives here with its own number.

**When.** Exactly while Lovable is the source in the sense the rest of the
application already uses — the synchronisation follows Lovable (COMPARE or
APPLY) and has not been cut over (`source_ownership.FOLLOWING_MODES`, owner
decision E9 of 12.11). A number taken in COMPARE collides on the first APPLY
night just the same. Final cutover lifts the guard for good, and so does the
operator's OFF (the one lever E9 keeps for a pause). A never-activated install
has no control row and is never guarded. The owner can lift it while Lovable is
still the source with ``JURISTID_NATIVE_CREATION_WHILE_LOVABLE_IS_SOURCE`` —
for instance once Lovable numbers in a range of its own.

**Where.** In the domain service that allocates the number
(`services.create_matter` with ``assign_reference``), so every door is refused
by the same rule — `Uus teema`, `Saabunud`, Monitooring's «Uus teema», an MCP
write and a direct call — and each door asks `native_creation_paused` first
only to say so before anything is typed.

**What is not touched.** A creation that brings its source's own number never
allocates one: the synchronisation and every importer create through
`services.create_imported_matter` (``assign_reference=False``) with the
reference Lovable or the register gave, and OneNote-only archive Teemad carry
no reference at all. That is the bypass, and it is structural rather than a
flag: there is no keyword a person's request can pass to allocate a number
while the guard stands, and no view or MCP module reaches
`create_imported_matter` (`tests/test_native_creation_guard.py`). Work on an
existing Teema — files, notes, steps, attaching a finding — creates nothing
and is never refused here.
"""

from __future__ import annotations

from django.conf import settings

from app.core.errors import DomainError

#: The refusal, wherever a creation is refused: the form, `Saabunud`,
#: Monitooring and an MCP write. Says why and where to go instead.
NATIVE_CREATION_PAUSED = (
    "Uut teemat ei saa praegu Juristides luua: teemade allikas on Lovable'i register. "
    "Loo teema Lovable'is — Juristidesse jõuab see öise sünkroonimisega."
)

#: The explanation page's heading and paragraphs (`matters/creation_paused.html`).
PAUSED_HEADING = "Uued teemad luuakse praegu Lovable'is"
PAUSED_EXPLANATION = (
    "Kuni teemade allikas on Lovable'i register, saab uue teema luua ainult seal. "
    "Juristidesse jõuab see öise sünkroonimisega koos numbriga, mille Lovable talle andis.",
    "Juristides loodud teema saaks sama numbri, mille Lovable annab oma järgmisele teemale, "
    "ja öine sünkroonimine ei saaks Lovable'i teemat siis üle tuua.",
    "Olemasolevale teemale saab faile, märkmeid ja tegevusi lisada nagu ennegi.",
)

#: Monitooring → «Uued eelnõud», in place of the row's «Uus teema» button.
CANDIDATE_PAUSED_NOTE = "Uus teema luuakse Lovable'is. Olemasoleva teemaga saab siduda."


class NativeCreationPaused(DomainError):
    """A Teema would take the number Lovable gives its next topic (docs/adr/0241)."""

    def __init__(self) -> None:
        super().__init__(NATIVE_CREATION_PAUSED)


def lovable_is_source() -> bool:
    """Whether the synchronisation follows Lovable now: COMPARE or APPLY, not cut over.

    The one predicate «Lovable is the source» the application has
    (`source_ownership.FOLLOWING_MODES`, E9); one indexed read of the singleton.
    """
    from app.legacy_import.lovable_sync_models import LovableSyncControl
    from app.matters.source_ownership import FOLLOWING_MODES

    return LovableSyncControl.objects.filter(
        pk=1, mode__in=FOLLOWING_MODES, cut_over=False
    ).exists()


def native_creation_paused() -> bool:
    """Whether a Teema may not allocate its own number here now."""
    if getattr(settings, "NATIVE_CREATION_WHILE_LOVABLE_IS_SOURCE", False):
        return False
    return lovable_is_source()


def refuse_native_creation() -> None:
    """Raise `NativeCreationPaused` while a native Teema may not take a number."""
    if native_creation_paused():
        raise NativeCreationPaused()
