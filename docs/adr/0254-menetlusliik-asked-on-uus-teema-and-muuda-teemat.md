# ADR 0254 — `Menetlusliik` is asked again, on `Uus teema` and on `Muuda teemat`

- Status: accepted
- Date: 2026-12-11
- Decided by: the owner, 2026-12-11 («Let's keep it in the new topic as well. So it's basically everywhere.»)
- Supersedes: ADR 0090 §4 (`Menetlusliik` off `Uus teema`) and ADR 0097 §3 (`Menetlusliik` off `Muuda teemat`), on `Menetlusliik` only.
  Everything else in both ADRs stands.
- Related: ADR 0151 and its amendment of 2026-10-12 (`Õigusakt` «Koja ettepanek või pöördumine» is `Koja algatus`), ADR 0070
  (`Õigusakt` is not `Menetlusliik`), the live user test of 2026-12-10 (L-241).

## Context

ADR 0090 took `Menetlusliik` off `Uus teema` because the reviewed `Õigusakt` labels already say *siseriiklik* or *ELi*,
and ADR 0097 then took it off `Muuda teemat` so the correction screen would not ask what the capture screen never did.
Since then `Matter.track` could be written only by the Lovable synchronisation and by the `Koja algatus` rule, so a
Teema created in Juristid had no `Menetlusliik` at all and nobody could give it one. The register filter, the
statistics and the MCP readers all still read the column. The live user test of 2026-12-10 found the empty value
(L-241), and the owner decided to ask it again.

## Decision

1. **Both pages ask it**, from one field definition (`track_field`) and one partial
   (`matters/partials/menetlusliik_field.html`), directly after `Õigusakt`: the seven `Track` values as chips plus
   «Määramata», one answer, optional.
2. **`Õigusakt` still decides `Koja algatus`** (`resolve_track`). On `Uus teema`, the instrument «Koja ettepanek või
   pöördumine» makes the Teema `Koja algatus` whatever chip is ticked. On `Muuda teemat`, an instrument changed *to* it
   makes the Teema an initiative and one changed *away* from it ends one (`Koja algatus` → «Määramata» unless another
   chip is ticked); with the instrument unchanged, the chip is the answer. Choosing the `Koja algatus` chip directly
   is an initiative too, with the same `Saabus` rule (ADR 0151 §2).
3. **Nothing is derived** from the instrument beyond rule 2, for ADR 0090 §4's reason: no instrument entails a track.
4. **A `Muuda teemat` POST without the field** (a page opened before this change) leaves the stored value alone; only
   a posted «Määramata» clears it. On a synchronised Teema, turning `Koja algatus` on or off is refused as before
   (Lovable's `koja_ettepanek`, audit 2026-11-11 TL-01); the other tracks are Juristid's own.
5. Every write goes through `change_track`, so each change is one audited `MATTER_TRACK_CHANGED`. No migration.
