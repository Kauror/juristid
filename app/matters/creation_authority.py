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

**When** (owner's decisions of 2026-11-29). Throughout Lovable's authority
over the numbering: from the moment a Lovable register is established here
until the explicit final cutover — in APPLY, in COMPARE *and* in OFF. A
temporary pause of the synchronisation does not hand the numbering back: the
numbers Lovable gives meanwhile still arrive when the synchronisation resumes,
and a number taken here during the pause would collide with them just the same.
«Established» is a control row that follows Lovable or has ever run; an
independent installation without a Lovable register (no control row, or a row
that has never run and does not follow Lovable) is never guarded. Final cutover
lifts the guard for good. ``JURISTID_NATIVE_CREATION_WHILE_LOVABLE_IS_SOURCE``
remains as the code's switch for a future activation, and is **not** to be set
in production without a separately approved collision-safe numbering arrangement.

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

#: The refusal while the synchronisation follows Lovable (COMPARE or APPLY):
#: the form, `Saabunud`, Monitooring and an MCP write. Says why and where to go instead.
NATIVE_CREATION_PAUSED = (
    "Uut teemat ei saa praegu Juristides luua: teemade allikas on Lovable'i register. "
    "Loo teema Lovable'is — Juristidesse jõuab see öise sünkroonimisega."
)
#: The same refusal while the synchronisation is paused (OFF before cutover): it
#: must not promise that the Teema arrives the next night.
NATIVE_CREATION_PAUSED_SYNC_OFF = (
    "Uut teemat ei saa praegu Juristides luua: teemade allikas on Lovable'i register. "
    "Loo teema Lovable'is — sünkroonimine on praegu peatatud, nii et Juristidesse jõuab "
    "see pärast sünkroonimise jätkumist."
)

#: The explanation page's heading and paragraphs (`matters/creation_paused.html`).
PAUSED_HEADING = "Uued teemad luuakse praegu Lovable'is"
PAUSED_EXPLANATION = (
    "Kuni teemade allikas on Lovable'i register, saab uue teema luua ainult seal. "
    "Juristidesse jõuab see öise sünkroonimisega koos numbriga, mille Lovable talle andis.",
    "Juristides loodud teema saaks sama numbri, mille Lovable annab oma järgmisele teemale, "
    "ja sünkroonimine ei saaks Lovable'i teemat siis üle tuua.",
    "Olemasolevale teemale saab faile, märkmeid ja tegevusi lisada nagu ennegi.",
)
PAUSED_EXPLANATION_SYNC_OFF = (
    "Kuni teemade allikas on Lovable'i register, saab uue teema luua ainult seal. "
    "Sünkroonimine on praegu peatatud: Lovable'is loodud teema jõuab Juristidesse koos "
    "oma numbriga pärast sünkroonimise jätkumist.",
    *PAUSED_EXPLANATION[1:],
)

#: Monitooring → «Uued eelnõud», in place of the row's «Uus teema» button.
CANDIDATE_PAUSED_NOTE = "Uus teema luuakse Lovable'is. Olemasoleva teemaga saab siduda."

#: The states in which the guard stands.
FOLLOWING = "following"
SYNC_OFF = "sync_off"


class NativeCreationPaused(DomainError):
    """A Teema would take the number Lovable gives its next topic (docs/adr/0241)."""

    def __init__(self, message: str = NATIVE_CREATION_PAUSED) -> None:
        super().__init__(message)


def creation_block() -> str | None:
    """Why a native Teema may not take a number now: ``FOLLOWING``, ``SYNC_OFF`` or None.

    One indexed read of the control singleton. Guarded while a Lovable register
    is established and not cut over: the row follows Lovable (COMPARE, APPLY),
    or it is OFF but the synchronisation has run here (a pause, not a fresh
    install). The code switch lifts it (see the module docstring).
    """
    if getattr(settings, "NATIVE_CREATION_WHILE_LOVABLE_IS_SOURCE", False):
        return None
    from django.db.models import Exists, Q

    from app.legacy_import.lovable_sync_models import LovableSyncControl, LovableSyncRun
    from app.matters.source_ownership import FOLLOWING_MODES

    mode = (
        LovableSyncControl.objects.filter(pk=1, cut_over=False)
        .filter(Q(mode__in=FOLLOWING_MODES) | Exists(LovableSyncRun.objects.all()))
        .values_list("mode", flat=True)
        .first()
    )
    if mode is None:
        return None
    return FOLLOWING if mode in FOLLOWING_MODES else SYNC_OFF


def lovable_is_source() -> bool:
    """Whether Lovable holds the numbering authority now (guarded state, any mode)."""
    return creation_block() is not None


def native_creation_paused() -> bool:
    """Whether a Teema may not allocate its own number here now."""
    return creation_block() is not None


def refusal_message(block: str | None = None) -> str:
    """The refusal for this state; a paused synchronisation promises no next night."""
    block = creation_block() if block is None else block
    return NATIVE_CREATION_PAUSED_SYNC_OFF if block == SYNC_OFF else NATIVE_CREATION_PAUSED


def explanation(block: str | None) -> tuple[str, ...]:
    return PAUSED_EXPLANATION_SYNC_OFF if block == SYNC_OFF else PAUSED_EXPLANATION


def refuse_native_creation() -> None:
    """Raise `NativeCreationPaused` while a native Teema may not take a number."""
    block = creation_block()
    if block is not None:
        raise NativeCreationPaused(refusal_message(block))
