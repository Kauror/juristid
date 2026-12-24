"""Which `Hetkeseis` normally fits which `Õigusakt` — guidance for `Uus teema`, never a rule.

The owner's approved matrix, after lawyer feedback (docs/adr/0130). When somebody
filing a new Teema ticks an `Õigusakt`, the `Hetkeseis` chips that do not normally
fit any ticked instrument are drawn **dimmed**. That is the whole effect.

What this module is not, stated because each one would be an easy next step:

* **Not validation.** The server accepts every valid combination exactly as it
  did before. Nothing here is imported by a form's `clean`, a service or a
  model, and no combination is refused, normalised or rewritten on save — real
  files do things the matrix calls unusual, and the lawyer who files one is
  right about it.
* **Not a filter.** No stage is hidden or disabled; a dimmed chip is clickable,
  focusable and, once chosen, looks exactly like any other chosen chip.
* **Not inference.** Nothing writes `Matter.stage` or `Matter.track` from this.
  `Õigusakt` describes the instrument and `Menetlusliik` the procedure, and
  neither is derived from the other (docs/adr/0090 §4).
* **Not about Valdkonnad.** No policy area is suggested, dimmed or filtered by
  anything here.

Two visual states only — normal and dimmed. No ranking, no score, no "recommended".

**Several instruments combine by union.** A stage stays normal when it is normal
for *at least one* ticked instrument and is dimmed only when it is atypical for
every one of them. One Teema can legitimately span a directive and the act that
transposes it, or a VTK and the law that follows it, and an intersection would
dim exactly the stages such a file moves through.

**Keys, never labels.** Instruments are `LegalInstrumentType.key`
(`app.taxonomy.legal_instruments`), stages `StageVocabulary.key`
(`app.workflow.reference_stages`). A label can be reworded by the department
without touching this file; a key cannot change without a migration, and
`tests/test_stage_guidance.py` holds this matrix to both vocabularies.

`Määramata` — no stage at all — is always normal, and so is `other` («Muu»):
"not decided yet" and "something else" are honest answers for every instrument.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

#: The stage keys that are never dimmed, whatever is ticked. `Määramata` is the
#: absence of a stage and has no key, so it is not in this set: a chip without a
#: stage key is simply never touched.
#:
#: «Rohkem ei tegele» joined «Muu» with version 3.0 of the vocabulary
#: (docs/adr/0131 §9): Koda deciding to stop is an honest answer for every
#: instrument, not one that fits some procedures and not others.
ALWAYS_TYPICAL_STAGE_KEYS: frozenset[str] = frozenset({"other", "monitoring_stopped"})

_DOMESTIC_LAW_STAGES = frozenset(
    {"idea", "consultation", "government", "parliament", "awaiting_entry", "in_force"}
)

#: ``instrument key -> stage keys that normally fit it``, as the owner approved
#: it (docs/adr/0130 §5). `other` is listed on every row for legibility; it is
#: also guaranteed by :data:`ALWAYS_TYPICAL_STAGE_KEYS`.
TYPICAL_STAGES_BY_INSTRUMENT: Mapping[str, frozenset[str]] = {
    "vtk": frozenset({"idea", "other"}),
    "seadus": _DOMESTIC_LAW_STAGES | {"other"},
    # A regulation is adopted by the government or a minister, not the Riigikogu.
    "maarus": (_DOMESTIC_LAW_STAGES - {"parliament"}) | {"other"},
    "koja-ettepanek": frozenset({"idea", "other"}),
    "strateegia-arengukava-tegevuskava": frozenset({"idea", "consultation", "government", "other"}),
    "muu-siseriiklik": _DOMESTIC_LAW_STAGES | {"other"},
    "eli-konsultatsioon": frozenset({"estonian_eu_position", "eu_procedure", "other"}),
    "direktiiv": frozenset(
        {
            "estonian_eu_position",
            "eu_procedure",
            "awaiting_entry",
            "awaiting_transposition",
            "other",
        }
    ),
    # Directly applicable: an EU regulation is not transposed, so
    # `awaiting_transposition` stays dimmed for it on purpose.
    "el-maarus": frozenset(
        {"estonian_eu_position", "eu_procedure", "awaiting_entry", "in_force", "other"}
    ),
    "muu-eli-dokument": frozenset(
        {
            "estonian_eu_position",
            "eu_procedure",
            "awaiting_entry",
            "in_force",
            "awaiting_transposition",
            "other",
        }
    ),
}


#: What an atypical chip's explanation adds while it is dimmed — the dimming in
#: words, for a keyboard and a screen reader, and for a chosen chip, which is
#: never drawn dimmed (docs/adr/0130, amendment of 2026-10-09 («not colour alone»)). A description,
#: not a warning: it says the stage is unusual here and that it may be chosen.
ATYPICAL_STAGE_NOTE = "Valitud õigusakti puhul tavaliselt ei kasutata, kuid valida võib."


#: `STAGE_PREFILL_NOTE` («Hetkeseis valiti õigusakti järgi — muuda, kui teema on
#: mujal.») was here. The prefill still chooses the stage; the sentence that
#: announced it is retired by the owner's decision of 2026-10-12 — the chosen
#: chip is the feedback (docs/adr/0130, amendment of 2026-10-12;
#: tests/test_retired_ui_contract.py).


def prefill_stage_by_instrument() -> dict[str, str]:
    """The instruments whose matrix row names exactly one meaningful stage, and that stage.

    The conservative rule, read off the approved matrix rather than written
    beside it: an instrument whose normal stages, apart from the two that are
    normal everywhere (`Muu`, `Rohkem ei tegele`), are exactly one stage
    *determines* that stage — a `VTK` is an idea, and so is the Chamber's own
    proposal. Every other instrument (`Seadus`, `Määrus`, `ELi määrus`, `ELi
    direktiiv`, …) leaves several stages normal, and the instrument alone does
    not say which, so nothing is chosen for it.
    """
    prefill: dict[str, str] = {}
    for key, stages in TYPICAL_STAGES_BY_INSTRUMENT.items():
        meaningful = stages - ALWAYS_TYPICAL_STAGE_KEYS
        if len(meaningful) == 1:
            prefill[key] = next(iter(meaningful))
    return dict(sorted(prefill.items()))


#: The stage a bill's own number in the title settles: «… seadus (235 SE)» is
#: before the Riigikogu. By instrument, because only a `Seadus` carries one
#: (docs/adr/0130, amendment of 2026-12-24).
BILL_NUMBER_STAGE_BY_INSTRUMENT: Mapping[str, str] = {"seadus": "parliament"}


def typical_stage_keys(instrument_keys: Iterable[str]) -> frozenset[str] | None:
    """The stage keys that stay normal for these instruments, or ``None`` for "all of them".

    ``None`` when nothing is ticked — no guidance at all — and also when a ticked
    instrument has no row here. An instrument the matrix does not know (a type
    added to the vocabulary later, or a retired one) contributes *every* stage
    to the union rather than none: guidance that is missing must never read as
    guidance that something is unusual.
    """
    chosen = [key for key in instrument_keys if key]
    if not chosen:
        return None
    typical: set[str] = set(ALWAYS_TYPICAL_STAGE_KEYS)
    for key in chosen:
        row = TYPICAL_STAGES_BY_INSTRUMENT.get(key)
        if row is None:
            return None
        typical |= row
    return frozenset(typical)


def atypical_stage_keys(
    stage_keys: Iterable[str], instrument_keys: Iterable[str]
) -> frozenset[str]:
    """Which of these stages are drawn dimmed for these instruments.

    The Teema header's `Hetkeseis` menu, which the server draws and which has no
    `Õigusakt` control beside it to follow (docs/adr/0130, amendment of
    2026-12-24). Presentation only, like everything here.
    """
    typical = typical_stage_keys(instrument_keys)
    if typical is None:
        return frozenset()
    return frozenset(key for key in stage_keys if key and key not in typical)


def stage_guidance_payload(*, prefill: bool = False, from_title: bool = False) -> dict[str, Any]:
    """The matrix as the page's script reads it, serialised with `json_script`.

    Plain lists, sorted, so the rendered page is deterministic. The script
    applies the same union rule as :func:`typical_stage_keys`, and the browser
    suite holds the two to each other.

    ``prefill`` is `Uus teema`'s only: the instruments that choose a stage on
    an empty, untouched `Hetkeseis` — silently, since 2026-10-12. `Muuda
    teemat` never chooses a stage for a Teema that already exists.

    ``from_title`` lets the script read `Pealkiri` as well: the instrument it
    names, and the stage a bill's number settles. The view leaves it off when a
    refused save comes back with a title, because everything on that page has
    already been before the lawyer once.
    """
    payload: dict[str, Any] = {
        "always": sorted(ALWAYS_TYPICAL_STAGE_KEYS),
        "atypical_note": ATYPICAL_STAGE_NOTE,
        "instruments": {
            key: sorted(stages) for key, stages in sorted(TYPICAL_STAGES_BY_INSTRUMENT.items())
        },
    }
    if prefill:
        payload["prefill"] = prefill_stage_by_instrument()
    if from_title:
        payload["bill_number"] = dict(sorted(BILL_NUMBER_STAGE_BY_INSTRUMENT.items()))
    return payload
