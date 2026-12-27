"""The rule vocabularies, in one readable place.

Everything the analyser recognises is written down here as data: which words
suggest which Valdkond and how much they count, which phrases make a date a
response deadline and which make it a decoy, what marks a legislative title,
which cues name a Menetlusliik. A maintainer should be able to answer «miks see
seda pakub?» by reading this file, without reading the code that applies it.

Three properties every entry keeps:

* **Closed lists, matched on word boundaries.** No stemmer, no similarity, no
  model. An Estonian stem is matched by writing the stem and letting the
  ending vary — ``käibemaks`` finds *käibemaksu*, *käibemaksuga* — which is a
  spelled-out prefix, not fuzziness (docs/adr/0026).
* **Weights say how specific a word is.** *Käibemaksuseadus* can only mean one
  area; *maks* is in half the documents Koda receives. A generic word scores
  very little, a legal term scores a lot, and the thresholds in
  `analysis.py` are set so that one generic word never carries a suggestion.
* **Keys are stable identifiers, never database primary keys.** Policy areas
  are addressed by ``PolicyArea.key`` and tracks by ``Track`` values. A key
  that no longer exists in the active vocabulary is reported as a diagnostic
  and ignored, never mapped onto something else (`resolvers.py`).

The vocabulary is version-stamped. A change that alters what the same text
produces bumps ``RULES_VERSION``, so an evaluation run can say which rules it
measured.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.taxonomy.legal_instruments import OTHER_LEGAL_INSTRUMENT_KEYS
from app.workflow.enums import Track

RULES_VERSION = "1.2"


@dataclass(frozen=True)
class Signal:
    """One thing to look for, and how much finding it is worth."""

    #: A regular expression over casefolded text. Diacritics are kept: *õigus*
    #: and *oigus* are different words here (docs/adr/0026).
    pattern: str
    weight: int
    #: What the panel says this signal was — the words a person can look for.
    label: str = ""

    @property
    def regex(self) -> re.Pattern[str]:
        return _compile(self.pattern)


_COMPILED: dict[str, re.Pattern[str]] = {}


def _compile(pattern: str) -> re.Pattern[str]:
    found = _COMPILED.get(pattern)
    if found is None:
        found = re.compile(pattern, re.IGNORECASE)
        _COMPILED[pattern] = found
    return found


#: How many times one signal may count. A word repeated on every page of a
#: draft is one piece of evidence, not forty.
SIGNAL_HIT_CAP = 3

#: **An annex on its own may suggest, never fill.**
#:
#: A Menetlusliik or a Valdkond whose every piece of evidence came from an
#: annex is held one point below its HIGH threshold, whatever it scored. That
#: is a ceiling rather than a discount, and the difference is the whole point:
#: the annex in the evaluation corpus scores 74 for «riigihanked» against 46
#: for the covering letter's «keskkond», so halving it left 37 — still miles
#: over the threshold of 8, still HIGH, still filling a control on an envelope
#: no lawyer would file under procurement. A discount tuned to that document
#: would be a number that survives until the next long annex.
#:
#: The reason the score is so high is not a defect in the score. A comparison
#: table *is* mostly about procurement law: it names it in every row, because
#: naming every act the draft touches is what a comparison table is for. The
#: evidence is real and the conclusion is wrong, which is exactly the case a
#: confidence ceiling exists for.
#:
#: Capped rather than discarded, because an annex is still the department's
#: material: the area is still offered, with its evidence, as a MEDIUM
#: suggestion somebody can accept in one click (assisted-intake brief §16).
#:
#: A signal that fires in an annex *and* anywhere else is untouched. What is
#: capped is the annex being the only witness.
#:
#: One point below, rather than some fraction of the threshold, because the
#: only thing this number decides is *which side of HIGH* the rule lands on.
#: The score itself is left honest: the panel shows it, the ordering uses it,
#: and «Kasuta» is one click away.
ANNEX_ONLY_HIGH_MARGIN = 1

#: What a ministry writes on the front of an annex.
#:
#: Matched against the *start* of a normalised filename and of the file's own
#: first line, never against the body. Every pattern is anchored, and that is
#: the whole precision argument: a covering letter that ends «Lisad: 1. eelnõu,
#: 2. seletuskiri» names its annexes without being one, and an unanchored
#: «lisa» would classify the letter as the thing it is listing.
#:
#: Deliberately short and literal. Anything not recognised here is *not* an
#: annex and keeps its full weight, so the failure direction is "counted
#: normally" rather than "quietly discounted".
ANNEX_MARKERS = (
    _compile(r"^lisa(?:\s+\d+)?\b"),
    _compile(r"^(?:v[õo]rdlus)?tabel\b"),
    _compile(r"^m[õo]jude?\s+(?:anal[üu][üu]s|hinnang)\b"),
    _compile(r"^seletuskirja\s+lisa\b"),
    _compile(r"^annex\b"),
)


# ---------------------------------------------------------------------------
# Valdkonnad
# ---------------------------------------------------------------------------
#
# Keyed by the current PolicyArea.key values (app/taxonomy/reference_data.py,
# vocabulary version 4.0). The descriptions in that manifest say what each
# area is meant to hold; the signals below are the words a document uses when
# it is about that thing.
#
# Every key here names an area that is *offered* today, and
# `tests/test_assisted_intake.py` holds the two lists to each other. A rule for
# a retired area is not preserved work, it is a rule that can never fire — the
# resolver reads `selectable_policy_areas()`, so it would match text, score it
# and then resolve to nothing. Version 4.0 withdrew `koalitsioonilepped` and
# `eli-oiguse-ulevotmine`, and their signal blocks went with them; the rows,
# the relations and every Matter filed under either are untouched
# (docs/adr/0088 §3, `taxonomy/0007`).
#
# Weights: 5 — a law's name or a term that belongs to one area only; 3–4 — a
# specific legal term; 2 — a domain word; 1 — a generic word that only
# supports a stronger one.

AREA_RULES: dict[str, tuple[Signal, ...]] = {
    "maksejouetus": (
        Signal(r"\bmaksejõuetus", 5, "maksejõuetus"),
        Signal(r"\bpankrot", 4, "pankrot"),
        Signal(r"\bsaneerimi", 4, "saneerimine"),
        Signal(r"\bvõlgade ümberkujundami", 4, "võlgade ümberkujundamine"),
        Signal(r"\bpankrotihaldur", 3, "pankrotihaldur"),
        Signal(r"\blikvideerimi", 1, "likvideerimine"),
    ),
    "raamatupidamine": (
        Signal(r"\braamatupidamise seadus", 5, "raamatupidamise seadus"),
        Signal(r"\braamatupidami", 4, "raamatupidamine"),
        Signal(r"\bmajandusaasta aruan", 4, "majandusaasta aruanne"),
        Signal(r"\bkestlikkusaruan", 3, "kestlikkusaruandlus"),
        Signal(r"\baudiit", 3, "audit"),
        Signal(r"\bfinantsaruan", 3, "finantsaruandlus"),
        Signal(r"\baruandlus", 1, "aruandlus"),
    ),
    "intellektuaalomand": (
        Signal(r"\bintellektuaalomand", 5, "intellektuaalomand"),
        Signal(r"\bautoriõigus", 4, "autoriõigus"),
        Signal(r"\bkaubamärk", 4, "kaubamärk"),
        Signal(r"\bärisaladus", 4, "ärisaladus"),
        Signal(r"\btööstusomand", 4, "tööstusomand"),
        Signal(r"\bpatent", 3, "patent"),
        Signal(r"\blitsents", 2, "litsents"),
    ),
    "toetusmeetmed": (
        Signal(r"\briigiabi", 5, "riigiabi"),
        Signal(r"\btoetusmee[td]", 4, "toetusmeede"),
        Signal(r"\bstruktuuri(?:fond|toetus)", 3, "struktuuritoetus"),
        Signal(r"\btaasterahastu", 3, "taasterahastu"),
        Signal(r"\binvesteeringutoetus", 3, "investeeringutoetus"),
        Signal(r"\brahastamisvahend", 2, "rahastamisvahend"),
        Signal(r"\btoetus", 1, "toetus"),
    ),
    "oigusloome": (
        Signal(r"\bhea õigusloome", 5, "hea õigusloome"),
        Signal(r"\bkaasamise hea tava", 5, "kaasamise hea tava"),
        Signal(r"\bnormitehni", 3, "normitehnika"),
        Signal(r"\bõigusloome", 2, "õigusloome"),
        Signal(r"\bmõju(?:de)? ?analüüs", 2, "mõjuanalüüs"),
        Signal(r"\bhalduskoormus", 2, "halduskoormus"),
    ),
    "energeetika": (
        Signal(r"\belektrituruseadus", 5, "elektrituruseadus"),
        Signal(r"\benergiamajanduse korralduse seadus", 5, "energiamajanduse korralduse seadus"),
        Signal(r"\belektritur", 4, "elektriturg"),
        Signal(r"\bvõrgutasu", 4, "võrgutasu"),
        Signal(r"\btaastuvenerg", 4, "taastuvenergia"),
        Signal(r"\bvarustuskindlus", 3, "varustuskindlus"),
        Signal(r"\benergiamajandus", 3, "energiamajandus"),
        Signal(r"\bkaugkü[tl]", 3, "kaugküte"),
        Signal(r"\b(?:tuule|päikese)par[gk]", 3, "tuule- või päikesepark"),
        Signal(r"\bmaagaas", 2, "maagaas"),
        Signal(r"\belektri", 1, "elekter"),
        Signal(r"\benergia", 1, "energia"),
        Signal(r"\bkütus", 1, "kütus"),
    ),
    "riigihanked": (
        Signal(r"\briigihangete seadus", 5, "riigihangete seadus"),
        Signal(r"\briigihan[gk]", 5, "riigihange"),
        Signal(r"\bhankemenetlus", 4, "hankemenetlus"),
        Signal(r"\bvaidlustuskomisjon", 4, "vaidlustuskomisjon"),
        Signal(r"\bhankeleping", 3, "hankeleping"),
        Signal(r"\bhankija", 3, "hankija"),
        Signal(r"\bpakkuja", 2, "pakkuja"),
    ),
    "haridus": (
        Signal(r"\bkutseharidus", 4, "kutseharidus"),
        Signal(r"\bkõrgharidus", 4, "kõrgharidus"),
        Signal(r"\bharidussüsteem", 4, "haridussüsteem"),
        Signal(r"\bkutseõp", 4, "kutseõpe"),
        Signal(r"\btäiskasvanuharidus", 4, "täiskasvanuharidus"),
        Signal(r"\bõppekava", 3, "õppekava"),
        Signal(r"\bülikool", 2, "ülikool"),
        Signal(r"\bharidus", 1, "haridus"),
        Signal(r"\boskus", 1, "oskused"),
    ),
    "tarbijakaitse": (
        Signal(r"\btarbijakaitse", 5, "tarbijakaitse"),
        Signal(r"\bebaaus\w* kaubandustava", 4, "ebaausad kaubandustavad"),
        Signal(r"\btarbija", 3, "tarbija"),
        Signal(r"\bmüügitingimus", 2, "müügitingimused"),
        Signal(r"\bgarantii", 2, "garantii"),
        Signal(r"\be-kaubandus", 2, "e-kaubandus"),
    ),
    "alkohol-tubakas": (
        Signal(r"\balkoholiseadus", 5, "alkoholiseadus"),
        Signal(r"\btubakaseadus", 5, "tubakaseadus"),
        Signal(r"\balkohol", 4, "alkohol"),
        Signal(r"\btubak", 4, "tubakas"),
        Signal(r"\b(?:e-sigaret|nikotiin)", 4, "e-sigaret või nikotiin"),
    ),
    "digiteemad": (
        Signal(r"\bküberturvalisuse seadus", 5, "küberturvalisuse seadus"),
        Signal(r"\bküberturv", 4, "küberturvalisus"),
        Signal(r"\btehis(?:intellekt|aru)", 4, "tehisintellekt"),
        Signal(r"\bandmekaitse", 3, "andmekaitse"),
        Signal(r"\bisikuandme", 3, "isikuandmed"),
        Signal(r"\bdigiteenus", 3, "digiteenus"),
        Signal(r"\be-teenus", 3, "e-teenus"),
        Signal(r"\binfoühiskonna teenus", 3, "infoühiskonna teenus"),
        Signal(r"\binfosüsteem", 1, "infosüsteem"),
        Signal(r"\bdigi", 1, "digi-"),
        Signal(r"\bplatvorm", 1, "platvorm"),
    ),
    "finantsoigus-rahapesu": (
        Signal(r"\brahapesu", 5, "rahapesu"),
        Signal(r"\bterrorismi rahastami", 5, "terrorismi rahastamine"),
        Signal(r"\bkrediidiasutus", 4, "krediidiasutus"),
        Signal(r"\bmakseteenus", 4, "makseteenus"),
        Signal(r"\bfinantsteenus", 3, "finantsteenus"),
        Signal(r"\binvesteerimisfond", 3, "investeerimisfond"),
        Signal(r"\bfinantsinspektsioon", 3, "Finantsinspektsioon"),
        Signal(r"\bkrüptovara", 3, "krüptovara"),
        Signal(r"\bväärtpaber", 3, "väärtpaber"),
        Signal(r"\btarbijakrediit", 2, "tarbijakrediit"),
        Signal(r"\bkindlustus", 2, "kindlustus"),
        Signal(r"\bkrediid", 1, "krediit"),
    ),
    "ehitus": (
        Signal(r"\behitusseadustik", 5, "ehitusseadustik"),
        Signal(r"\bplaneerimisseadus", 5, "planeerimisseadus"),
        Signal(r"\behitusl[ou]", 4, "ehitusluba"),
        Signal(r"\b(?:detail|üld)planeering", 4, "planeering"),
        Signal(r"\behitusprojekt", 3, "ehitusprojekt"),
        Signal(r"\bplaneering", 2, "planeering"),
        Signal(r"\behiti", 2, "ehitis"),
        Signal(r"\behitus", 2, "ehitus"),
        Signal(r"\bkinnis(?:vara|asja)", 2, "kinnisvara"),
    ),
    "arioigus": (
        Signal(r"\bäriseadustik", 5, "äriseadustik"),
        Signal(r"\bvõlaõigusseadus", 5, "võlaõigusseadus"),
        Signal(r"\btsiviilseadustik", 4, "tsiviilseadustiku üldosa seadus"),
        Signal(r"\büh[ie]nguõigus", 4, "ühinguõigus"),
        Signal(r"\bäriõigus", 4, "äriõigus"),
        Signal(r"\bäriühing", 3, "äriühing"),
        Signal(r"\bosaühing", 3, "osaühing"),
        Signal(r"\baktsiaselts", 3, "aktsiaselts"),
        Signal(r"\bäriregist", 3, "äriregister"),
        Signal(r"\bosanik", 2, "osanik"),
        Signal(r"\btsiviilkohtumenetlus", 2, "tsiviilkohtumenetlus"),
        Signal(r"\bleping", 1, "leping"),
    ),
    "valistoojoud": (
        Signal(r"\bvälismaalaste seadus", 5, "välismaalaste seadus"),
        Signal(r"\bvälistööjõu", 5, "välistööjõud"),
        Signal(r"\bvälismaalas", 4, "välismaalane"),
        Signal(r"\belamisl[ou]", 4, "elamisluba"),
        Signal(r"\blühiajali\w* töötami", 4, "lühiajaline töötamine"),
        Signal(r"\brändepoliitik", 4, "rändepoliitika"),
        Signal(r"\bsisserände piirarv", 3, "sisserände piirarv"),
        Signal(r"\bviisa", 2, "viisa"),
    ),
    "maksud-ja-toll": (
        Signal(r"\bkäibemaksuseadus", 5, "käibemaksuseadus"),
        Signal(r"\btulumaksuseadus", 5, "tulumaksuseadus"),
        Signal(r"\btolliseadus", 5, "tolliseadus"),
        Signal(r"\bmaksukorraldus", 5, "maksukorraldus"),
        Signal(r"\bkäibemaks", 5, "käibemaks"),
        Signal(r"\btulumaks", 5, "tulumaks"),
        Signal(r"\bsotsiaalmaks", 4, "sotsiaalmaks"),
        Signal(r"\baktsiis", 4, "aktsiis"),
        Signal(r"\bmaksuhaldur", 4, "maksuhaldur"),
        Signal(r"\bmaksu- ja tolliamet", 3, "Maksu- ja Tolliamet"),
        Signal(r"\bmaksustami", 3, "maksustamine"),
        Signal(r"\bmaksukohustus", 3, "maksukohustus"),
        Signal(r"\btoll", 3, "toll"),
        Signal(r"\bmaksud", 2, "maksud"),
        Signal(r"\bmaksumäär", 3, "maksumäär"),
        Signal(r"\bdeklaratsioon", 1, "deklaratsioon"),
    ),
    "toosuhted-tookeskkond": (
        Signal(r"\btöölepingu seadus", 5, "töölepingu seadus"),
        Signal(r"\btööleping", 5, "tööleping"),
        Signal(r"\btööaeg|\btööaja", 4, "tööaeg"),
        Signal(r"\btöötasu", 4, "töötasu"),
        Signal(r"\btöötervishoi", 4, "töötervishoid"),
        Signal(r"\btööohutus", 4, "tööohutus"),
        Signal(r"\btöökeskkon", 4, "töökeskkond"),
        Signal(r"\bkollektiivleping", 4, "kollektiivleping"),
        Signal(r"\btöövaidlus", 4, "töövaidlus"),
        Signal(r"\btöösuh", 4, "töösuhe"),
        Signal(r"\bpuhkus", 3, "puhkus"),
        Signal(r"\blähetus", 3, "lähetus"),
        Signal(r"\btöötuskindlustus", 3, "töötuskindlustus"),
        Signal(r"\btöötaja", 1, "töötaja"),
        Signal(r"\btööandja", 1, "tööandja"),
        Signal(r"\bpalk|\bpalga", 1, "palk"),
    ),
    "keskkond": (
        Signal(r"\bkeskkonnaseadustik", 5, "keskkonnaseadustik"),
        Signal(r"\bjäätmeseadus", 5, "jäätmeseadus"),
        Signal(r"\bpakendiseadus", 5, "pakendiseadus"),
        Signal(r"\bkeskkonnatasu", 5, "keskkonnatasu"),
        Signal(r"\bkeskkonnamõju", 4, "keskkonnamõju"),
        Signal(r"\bkeskkonnal[ou]", 4, "keskkonnaluba"),
        Signal(r"\bjäätme", 4, "jäätmed"),
        Signal(r"\b(?:heitkogus|kasvuhoonegaas)", 4, "heitkogused"),
        Signal(r"\bpakend", 3, "pakend"),
        Signal(r"\bringmajandus", 3, "ringmajandus"),
        Signal(r"\bkliima", 3, "kliima"),
        Signal(r"\breostus", 3, "reostus"),
        Signal(r"\blooduskaitse", 3, "looduskaitse"),
        Signal(r"\bsüsinik", 2, "süsinik"),
        Signal(r"\bkeskkon", 2, "keskkond"),
        Signal(r"\bvee", 1, "vesi"),
    ),
    "arengukavad-strateegiad": (
        Signal(r"\barengustrateegi", 5, "arengustrateegia"),
        Signal(r"\barengukava", 5, "arengukava"),
        Signal(r"\bstrateegia", 4, "strateegia"),
        Signal(r"\beesti 2035", 4, "Eesti 2035"),
        Signal(r"\btegevuskava", 2, "tegevuskava"),
        Signal(r"\bpikaajali", 1, "pikaajaline"),
        Signal(r"\bvisioon", 1, "visioon"),
    ),
}

#: Below this a policy area is not offered at all: one generic word is noise.
AREA_MEDIUM_THRESHOLD = 4
#: From this a policy area may be pre-checked on an empty form.
AREA_HIGH_THRESHOLD = 8
#: How many areas the panel offers. Three useful candidates beat a list of
#: everything that scored once (brief §10).
AREA_LIMIT = 3


# ---------------------------------------------------------------------------
# Menetlusliik
# ---------------------------------------------------------------------------
#
# Keyed by Track values. `requires` names signal labels that must *all* be
# present before the track may reach HIGH: transposition needs both the act
# of transposing and a directive to transpose, or it is somebody's remark
# about EU law in an otherwise domestic draft.


@dataclass(frozen=True)
class TrackRule:
    signals: tuple[Signal, ...]
    requires: tuple[str, ...] = ()
    #: The highest confidence this rule may reach on its own. Koda's own
    #: initiative is never inferred confidently from an incoming document.
    ceiling: str = "HIGH"


TRACK_RULES: dict[str, TrackRule] = {
    Track.EU_INITIATIVE: TrackRule(
        signals=(
            Signal(r"\bcom\s*\(\s*\d{4}\s*\)\s*\d+", 5, "COM-viide"),
            Signal(
                r"\beuroopa komisjoni? (?:ettepanek|algatus|teatis|konsultatsioon)",
                4,
                "Euroopa Komisjoni ettepanek",
            ),
            Signal(r"\b(?:eli|el-i|euroopa liidu) algatus", 4, "ELi algatus"),
            Signal(
                r"\beuroopa parlamendi ja nõukogu (?:määrus|direktiiv)\w*\s+(?:eelnõu|ettepanek)",
                4,
                "EP ja nõukogu õigusakti ettepanek",
            ),
            Signal(
                r"\bproposal for a (?:regulation|directive)",
                4,
                "proposal for a regulation/directive",
            ),
            Signal(r"\bseisukohtade kujundami", 2, "seisukohtade kujundamine"),
            Signal(r"\beesti seisukoh", 2, "Eesti seisukohad"),
            Signal(r"\beuropean commission", 2, "European Commission"),
            Signal(r"\bavalik\w* konsultatsioon", 1, "avalik konsultatsioon"),
        ),
    ),
    Track.NATIONAL_TRANSPOSITION: TrackRule(
        signals=(
            Signal(r"\bülevõtmi", 4, "ülevõtmine"),
            Signal(r"\büle võ[te]", 3, "ülevõtmine"),
            Signal(r"\bharmoneeri", 2, "ülevõtmine"),
            Signal(r"\bdirektiiv", 3, "direktiiv"),
            Signal(r"\b\d{4}/\d{1,4}/(?:el|eü)\b", 2, "direktiiv"),
            Signal(r"\btranspon", 2, "ülevõtmine"),
        ),
        requires=("ülevõtmine", "direktiiv"),
    ),
    Track.STRATEGY: TrackRule(
        signals=(
            Signal(r"\barengukava", 4, "arengukava"),
            Signal(r"\barengustrateegi", 4, "arengustrateegia"),
            Signal(r"\bstrateegia", 4, "strateegia"),
            Signal(r"\bpikaajali\w* (?:kava|vaade|sihid)", 2, "pikaajaline kava"),
            Signal(r"\btegevuskava", 1, "tegevuskava"),
            Signal(r"\bvisioon", 1, "visioon"),
        ),
    ),
    Track.IMPLEMENTATION: TrackRule(
        signals=(
            Signal(r"\brakendus(?:juhend|juhis)|\bjuhendmaterjal", 4, "rakendusjuhend"),
            Signal(r"\bjärelevalve", 3, "järelevalve"),
            Signal(r"\brakendami\w*\s+(?:juhis|juhend|kord)", 3, "rakendamise juhis"),
            Signal(r"\brakendusakt", 2, "rakendusakt"),
            Signal(r"\bjuhend\b|\bjuhis\b", 2, "juhend"),
        ),
    ),
    Track.KODA_INITIATIVE: TrackRule(
        signals=(
            Signal(r"\bkoja (?:algatus|ettepanek|pöördumine)", 4, "Koja algatus"),
            Signal(r"\bkaubandus-tööstuskoja (?:algatus|ettepanek|pöördumine)", 4, "Koja algatus"),
            Signal(r"\bomaalgatus", 3, "omaalgatus"),
        ),
        ceiling="MEDIUM",
    ),
    Track.DOMESTIC: TrackRule(
        signals=(
            Signal(r"\bseaduse (?:muutmise )?(?:seaduse )?eelnõu", 4, "seaduse eelnõu"),
            Signal(r"\bväljatöötamiskavatsus|\bvtk\b", 4, "väljatöötamiskavatsus"),
            Signal(r"\bmääruse eelnõu", 3, "määruse eelnõu"),
            Signal(r"\bkooskõlastamiseks|\bkooskõlastusring", 2, "kooskõlastamine"),
            Signal(r"\beelnõude infosüsteem", 2, "eelnõude infosüsteem"),
            Signal(r"\bseletuskir", 1, "seletuskiri"),
            Signal(r"\briigikogu", 1, "Riigikogu"),
            Signal(r"\bvabariigi valitsus", 1, "Vabariigi Valitsus"),
            Signal(r"\bministeerium", 1, "ministeerium"),
        ),
    ),
}

#: EU signals of this strength make DOMESTIC unavailable: a national draft
#: that transposes a directive is NATIONAL_TRANSPOSITION, not both.
TRACK_EU_SUPPRESSES_DOMESTIC_AT = 3
TRACK_MEDIUM_THRESHOLD = 3
TRACK_HIGH_THRESHOLD = 5
#: The lead the strongest track needs over the runner-up to be HIGH alone.
TRACK_HIGH_MARGIN = 2


# ---------------------------------------------------------------------------
# Õigusakt
# ---------------------------------------------------------------------------
#
# Keyed by `LegalInstrumentType.key` (app/taxonomy/legal_instruments.py). What
# this answers is *what kind of instrument is in the envelope*, and it is not
# Menetlusliik: a file can be `ELi õiguse ülevõtmine` about a `Seadus`
# (docs/adr/0070 §1).
#
# **These signals are read from a document's head, never from its body**, and
# that is the whole difference between this table and the two above. Valdkond
# and Menetlusliik are properties of an envelope and legitimately pool across
# it; an instrument is what one document *is*, and it is written where a
# document says what it is — its title region, or a message's subject
# (docs/adr/0080). A comparison table naming a directive in every row is
# telling the truth about its own contents and nothing at all about what was
# submitted.
#
# Weights are therefore larger than the Valdkonna ones and the thresholds sit
# higher: a head line is a handful of words, each of them chosen, and there is
# no repetition to count.

#: Signals per instrument key. Two entries may share a label, in which case
#: they pool at the stronger weight — «seaduse eelnõu» is written several ways
#: and means one thing, exactly as the Menetlusliik table does it.
INSTRUMENT_RULES: dict[str, tuple[Signal, ...]] = {
    "seadus": (
        Signal(r"seaduse (?:muutmise )?(?:seaduse )?eeln[õo]u", 6, "seaduse eelnõu"),
        Signal(r"seaduseeln[õo]u", 6, "seaduse eelnõu"),
        Signal(r"\bseaduse muutmise seadus\b", 5, "seaduse muutmise seadus"),
        Signal(r"\w{3,}seadus(?:e|t|ega|ele|es|est)?\b", 4, "seadus"),
        Signal(r"\bseadus(?:e|t|ega|ele|es|est)?\b", 3, "seadus"),
    ),
    "maarus": (
        Signal(r"m[ää]{1,2}ruse (?:eeln[õo]u|kavand)", 6, "määruse eelnõu"),
        Signal(r"\bvabariigi valitsuse m[ää]{1,2}rus", 6, "Vabariigi Valitsuse määrus"),
        Signal(r"\bministri m[ää]{1,2}rus", 6, "ministri määrus"),
        Signal(r"\bm[ää]{1,2}rus(?:e|t|ega|ele|es|est)?\b", 3, "määrus"),
    ),
    "el-maarus": (
        Signal(
            r"\beuroopa parlamendi ja n[õo]ukogu m[ää]{1,2}rus",
            6,
            "Euroopa Parlamendi ja nõukogu määrus",
        ),
        Signal(r"\beuroopa komisjoni m[ää]{1,2}rus", 6, "Euroopa Komisjoni määrus"),
        Signal(r"\b(?:el|eli|euroopa liidu) m[ää]{1,2}rus", 6, "ELi määrus"),
        Signal(r"\bm[ää]{1,2}rus\w*\s*\(el\)", 6, "määrus (EL)"),
    ),
    "direktiiv": (
        Signal(r"\bdirektiiv(?:i|ile|iga|ist|id|ide)?\b", 6, "direktiiv"),
        Signal(r"\b\d{4}/\d{1,4}/(?:el|e[üu])\b", 4, "direktiivi number"),
    ),
    "vtk": (
        Signal(r"\bv[äa]ljat[öo][öo]tamiskavatsus", 6, "väljatöötamiskavatsus"),
        Signal(r"\bvtk\b", 5, "VTK"),
    ),
    "strateegia": (
        Signal(r"\barengustrateegia\w*", 6, "arengustrateegia"),
        Signal(r"\bstrateegia\w*", 6, "strateegia"),
    ),
    "arengukava": (Signal(r"\barengukava\w*", 6, "arengukava"),),
    "tegevuskava": (Signal(r"\btegevuskava\w*", 6, "tegevuskava"),),
    "visioon": (
        Signal(r"\bvisioonidokument\w*", 6, "visioonidokument"),
        Signal(r"\bvisioon(?:i|ile|iga)?\b", 4, "visioon"),
    ),
    "korraldus": (
        Signal(r"\bkorralduse (?:eeln[õo]u|kavand)", 6, "korralduse eelnõu"),
        Signal(r"\bvabariigi valitsuse korraldus", 6, "Vabariigi Valitsuse korraldus"),
        Signal(r"\bkorraldus(?:e|t|ega|ele)?\b", 3, "korraldus"),
    ),
    "kaskkiri": (
        Signal(r"\bk[äa]skkirja (?:eeln[õo]u|kavand)", 6, "käskkirja eelnõu"),
        Signal(r"\bk[äa]skkir(?:i|ja|jaga|jale)\b", 5, "käskkiri"),
    ),
    "el-teatis": (
        Signal(r"\b(?:euroopa )?komisjoni teatis\w*", 6, "Komisjoni teatis"),
        Signal(r"\bteatis(?:e|t|ega)?\b", 3, "teatis"),
    ),
    "konsultatsioon": (
        Signal(r"\bkonsultatsioonidokument\w*", 6, "konsultatsioonidokument"),
        Signal(r"\bavalik\w*\s+konsultatsioon\w*", 6, "avalik konsultatsioon"),
        Signal(r"\bkonsultatsioon(?:i|ile|iga)?\b", 3, "konsultatsioon"),
    ),
    "ettepanek": (
        Signal(r"\b(?:euroopa )?komisjoni ettepanek\w*", 5, "Komisjoni ettepanek"),
        Signal(r"\bettepanek(?:u|ut|uga|ule)?\b", 2, "ettepanek"),
    ),
    "kusitlus": (Signal(r"\bk[üu]sitlus\w*", 5, "küsitlus"),),
}

#: What says *a draft* without saying a draft **of what**.
#:
#: `Eelnõu` is a real vocabulary row and the register uses it exactly this way:
#: «Eelnõu, mille liiki allikas täpsemalt ei nimetanud». So it is offered only
#: when nothing above it has been evidenced anywhere in the envelope — a
#: specific kind always beats the generic one, and the two are never proposed
#: together (docs/adr/0080 §2).
INSTRUMENT_DRAFT_MARKERS: tuple[Signal, ...] = (
    Signal(r"\beeln[õo]u\w*", 6, "eelnõu"),
    Signal(r"\bkavand(?:i|it|iga|ile)?\b", 4, "kavand"),
)

#: The key `INSTRUMENT_DRAFT_MARKERS` produce, when they produce anything.
INSTRUMENT_DRAFT_KEY = "eelnou"

#: Keys no rule may ever produce, whatever a document says.
#:
#: `Muu` is a real vocabulary row and a person may tick it — but ticking it
#: makes `Õigusakti liik` required (`clean_legal_instrument_answer`), and a
#: machine has nothing to write there. A suggestion that puts a form into a
#: state it cannot be saved from is worse than no suggestion, so `Muu` is not
#: inferred and there is no rule keyed on it (docs/adr/0080 §3).
#:
#: All three of them, because the reviewed vocabulary splits the answer into
#: `Muu siseriiklik` and `Muu ELi dokument` and both reveal the same required
#: box. Belt and braces — neither has a rule and `_instrument_candidates`
#: already skips a key that is not offered — but the rule this states is about
#: what a machine may *conclude*, and it should not depend on there happening
#: to be no rule (`OTHER_LEGAL_INSTRUMENT_KEYS`, docs/adr/0090 §3).
INSTRUMENT_NEVER_INFERRED: frozenset[str] = OTHER_LEGAL_INSTRUMENT_KEYS

#: One key silences another inside the same document's head.
#:
#: An EU Regulation is not the Estonian ministerial `Määrus` beside it
#: (docs/adr/0070 §4), and «Euroopa Parlamendi ja nõukogu määrus» contains the
#: word that names the domestic kind. Reading both off one phrase would file
#: every EU regulation under two incomparable answers.
INSTRUMENT_SUPPRESSED_BY: dict[str, tuple[str, ...]] = {
    "maarus": ("el-maarus",),
}

#: The EU acts a domestic file cites rather than submits.
#:
#: An annex — a comparison table, an impact assessment — names the Regulation
#: or the Directive the draft answers to, in every row, because that is what
#: those documents are for. Where a domestic instrument already speaks for the
#: envelope, an EU act nothing but an annex names is **background**: it is not
#: offered at all, rather than offered weakly, because «Direktiiv» beside
#: «Seadus» on the panel is the reader proposing the wrong answer and inviting
#: one click to accept it (docs/adr/0070's ELi õiguse ülevõtmine worked
#: example, docs/adr/0080 §1).
#:
#: An EU act named by a document that is *not* an annex is untouched: a
#: Regulation sent for an opinion in its own right is the instrument, and the
#: envelope that carries it says so somewhere other than in a table of rows.
INSTRUMENT_EU_BACKGROUND: frozenset[str] = frozenset({"direktiiv", "el-maarus", "el-teatis"})

#: The kinds whose presence makes the above background: Estonian instruments,
#: which is what «ülevõtmine» produces.
INSTRUMENT_DOMESTIC: frozenset[str] = frozenset(
    {"seadus", "maarus", "vtk", "korraldus", "kaskkiri"}
)

#: Where a named instrument is the thing being *transposed* rather than the
#: thing submitted.
#:
#: ADR 0070's worked example: a domestic Act that transposes a directive is
#: `Seadus`, and the directive is background. A head line that says so in as
#: many words — «Direktiivi (EL) 2024/825 ülevõtmise seaduse eelnõu» — names
#: the directive and submits the Act, so the directive's own signals are
#: dropped from that line rather than scored against the Act (docs/adr/0080 §1).
INSTRUMENT_LINE_VETOES: dict[str, re.Pattern[str]] = {
    "direktiiv": _compile(r"\b[üu]le\s?v[õo]t|\btranspon|\bharmoneeri"),
}

#: Below this an instrument is not offered at all: one generic word in a
#: heading is not a classification.
INSTRUMENT_MEDIUM_THRESHOLD = 3
#: From this the best-speaking document's own kind may pre-fill an empty,
#: untouched control.
INSTRUMENT_HIGH_THRESHOLD = 6
#: The lead the best-speaking document needs over an equally-placed document
#: naming a **different** kind, before its own kind may fill anything.
#:
#: One strong head signal. Inside this margin two documents of the same
#: standing are disagreeing about what the envelope is, and the analyser does
#: not pick: both are offered with their evidence and nothing is filled in, the
#: same answer two formal headings that disagree already get (docs/adr/0060).
#:
#: A bundle really can be an Act *and* a Regulation — the field is plural and
#: ADR 0070 §2 says so — but choosing the higher-scoring of the two and filling
#: that one is not "both", it is the reader picking a winner between two
#: answers a person can tick in two clicks.
INSTRUMENT_HIGH_MARGIN = 6
#: How many instruments the panel offers. The same shape as `AREA_LIMIT`, and
#: for the same reason: three useful candidates beat a list of everything a
#: title happened to mention.
INSTRUMENT_LIMIT = 3

#: **A message on its own may suggest, never fill.**
#:
#: A `.msg` or `.eml` staged on `Uus teema` is read for its subject, its body
#: and its headers, and its attachments are deliberately never unpacked
#: (docs/adr/0072). So a subject naming an instrument is a person's shorthand
#: for something the analyser has not seen, and `attachment_count` says how
#: many files it has not seen rather than what any of them is. That is real
#: evidence and it is offered with «Kasuta»; it is not evidence strong enough
#: to fill a control unasked.
#:
#: Held one point below HIGH, exactly as `ANNEX_ONLY_HIGH_MARGIN` holds an
#: annex: what is refused is the confidence, never the finding.
MESSAGE_ONLY_HIGH_MARGIN = 1


# ---------------------------------------------------------------------------
# Arvamuse tähtaeg
# ---------------------------------------------------------------------------
#
# A date is not a deadline. The words around it are what make it one, and the
# words around it are also what make it a decoy: the letter's own date, the
# day an act enters into force, the date of the letter being answered.

#: Words that, in the same clause as a date, say *by this day* about a
#: response. One of these is enough for HIGH when nothing contradicts it.
DEADLINE_STRONG_CUES: tuple[Signal, ...] = (
    Signal(r"\bhiljemalt\b", 3, "hiljemalt"),
    Signal(r"\btähtae[gj]", 3, "tähtaeg"),
    Signal(r"\btähtpäev", 3, "tähtpäev"),
    Signal(r"\bkuupäevaks\b", 3, "kuupäevaks"),
    Signal(r"\bkuni\b", 2, "kuni"),
)

#: Verbs and nouns of asking: *palume esitada*, *ootame ettepanekuid*.
DEADLINE_REQUEST_CUES: tuple[Signal, ...] = (
    Signal(r"\bpalu(?:me|n|takse)\b", 2, "palume"),
    Signal(r"\boota(?:me|b|takse)\b", 2, "ootame"),
    Signal(r"\boodatud\b", 1, "oodatud"),
    Signal(r"\bsoovi(?:me|b)\b", 1, "soovime"),
)

#: What is being asked for. Weak alone; with a request verb they make MEDIUM.
DEADLINE_RESPONSE_CUES: tuple[Signal, ...] = (
    Signal(r"\barvamus", 2, "arvamus"),
    Signal(r"\bseisukoh", 2, "seisukoht"),
    Signal(r"\bettepanek", 2, "ettepanek"),
    Signal(r"\btagasisid", 2, "tagasiside"),
    Signal(r"\bkooskõlast", 2, "kooskõlastus"),
    Signal(r"\bkommentaar", 1, "kommentaar"),
    Signal(r"\bmärkus", 1, "märkus"),
    Signal(r"\bvasta", 1, "vastus"),
    Signal(r"\besita", 1, "esitada"),
    Signal(r"\bedasta", 1, "edastada"),
    Signal(r"\bteata", 1, "teatada"),
)

#: Clauses a date belongs to instead. Any of these in the same clause turns
#: the date into a decoy, whatever else the clause says.
DEADLINE_DECOY_CUES: tuple[Signal, ...] = (
    # The day a member state must have transposed a directive by. Only the
    # wordings that state that day: a letter asking for opinions on «direktiivi
    # ülevõtmise eelnõu» names a transposition and still sets its own deadline.
    Signal(r"\bülevõtmise\s+(?:tähtae[gj]|tähtpäev)", 0, "ülevõtmise tähtaeg"),
    Signal(r"\büle\s+(?:võtma|võtnud|võetud|võetakse)\b", 0, "ülevõtmine"),
    Signal(r"\btuleb\s+(?:\w+\s+){0,4}üle\s+võtta\b", 0, "ülevõtmine"),
    Signal(r"\btransponeeri", 0, "ülevõtmine"),
    Signal(r"\bjõustu", 0, "jõustumine"),
    Signal(r"\bkehtib alates|\bkehtima\b|\bkehtestat", 0, "kehtestamine"),
    Signal(r"\ballkirjasta", 0, "allkirjastamine"),
    Signal(r"\bkoostat|\bkoostas\b", 0, "koostamine"),
    Signal(r"\bvastu võet|\bvastu võtt", 0, "vastuvõtmine"),
    Signal(r"\bkinnitat", 0, "kinnitamine"),
    Signal(r"\bregistreerit", 0, "registreerimine"),
    Signal(r"\btoimu[sn]", 0, "toimumine"),
    Signal(r"\bsaadet", 0, "saatmine"),
    Signal(r"\bavaldat", 0, "avaldamine"),
    # «Teie 04.09.2026 nr …» and «Meie 05.09.2026 nr …» are the two letters'
    # own dates. The bare pronoun is not a decoy: «ootame Teie seisukohta
    # 18. septembriks» is a request.
    Signal(r"\bteie\s+(?:\d{1,2}\.\d{1,2}\.\d{2,4}|kirja\w*|nr\b)", 0, "Teie kiri"),
    Signal(r"\bmeie\s+(?:\d{1,2}\.\d{1,2}\.\d{2,4}|kirja\w*|nr\b)", 0, "Meie kiri"),
    Signal(r"\bdokumendi kuupäev", 0, "dokumendi kuupäev"),
    Signal(r"\bkuupäev\s*:", 0, "kuupäev"),
    Signal(r"\bkirja(?:ga|le)?\s+nr", 0, "kirja nr"),
    Signal(r"\bvastuseks\b", 0, "vastuseks"),
    Signal(r"\bseisuga\b", 0, "seisuga"),
    Signal(r"\bmuudet", 0, "muutmine"),
    Signal(r"\bredaktsioon", 0, "redaktsioon"),
)

#: What is asked for when a letter asks for an *answer*. The verbs of handing
#: something in are left out: a report is handed in too.
DEADLINE_ANSWER_CUES: tuple[Signal, ...] = tuple(
    signal
    for signal in DEADLINE_RESPONSE_CUES
    if signal.label not in {"esitada", "edastada", "teatada"}
)

#: Words from the list above that say what the draft or the letter is, rather
#: than what happens on the date: «palume arvamust *avaldatud* eelnõu kohta
#: hiljemalt …». Before the date, in a request that states its own last day,
#: they do not take the date away (`textscan._asks_by_this_day`).
DEADLINE_DESCRIBING_WORDS = re.compile(
    r"(?:allkirjastat|avaldat|kehtestat|kinnitat|koostat|muudet|registreerit|saadet)ud\w*"
    r"|redaktsioon\w*|vastuseks"
    r"|(?:teie|meie)\s+(?:\d{1,2}\.\d{1,2}\.\d{2,4}|kirja\w*|nr)|kirja(?:ga|le)?\s+nr",
    re.IGNORECASE,
)

#: A clause with one of these states a fact about the draft or a duty that
#: returns, and its day is not the day an answer is wanted by.
DEADLINE_OTHER_DUTY = re.compile(
    r"\b(?:on(?!\s+ooda)|oli|olema|olid|peab|peavad|tuleb|kehti\w*|iga|aasta\w*|täna|homme)\b",
    re.IGNORECASE,
)

#: «hiljemalt», with or without the weekday, right before a date.
LATEST_BY = re.compile(
    r"\bhiljemalt\s+(?:(?:esmas|teisi|kolma|nelja|ree|laupä|pühapä)\w*\s+)?$", re.IGNORECASE
)

#: How long after a letter's own date a day written without a year may be.
#: A letter asks for an answer within weeks; further off the day was another
#: year's, or another letter's.
YEARLESS_REACH_DAYS = 92

#: A date within this many characters of a document's start with no cue at
#: all is its dateline, not a deadline.
DATELINE_WINDOW = 200

#: How much of the clause on either side of a date is read for cues.
DEADLINE_CONTEXT_BEFORE = 200
DEADLINE_CONTEXT_AFTER = 120

#: «kolme nädala jooksul» — a deadline the letter states without a day. Shown
#: as a finding, never computed into a date: the day it counts from is not
#: something the analyser knows.
RELATIVE_DEADLINE = re.compile(
    r"\b(?P<count>\d{1,3}|ühe|kahe|kolme|nelja|viie|kuue|seitsme|kaheksa|üheksa|kümne|"
    r"neljateist(?:kümne)?|kolmekümne)\s+(?P<unit>tööpäeva|päeva|nädala|kuu)\s+jooksul\b",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Pealkiri
# ---------------------------------------------------------------------------

#: Language a legislative document's own heading carries. One of these on a
#: heading-shaped line near the start makes it a strong title candidate.
TITLE_STRONG_CUES: tuple[Signal, ...] = (
    Signal(r"\bseaduse (?:muutmise )?(?:seaduse )?eelnõu", 5, "seaduse eelnõu"),
    Signal(r"\bmääruse eelnõu", 5, "määruse eelnõu"),
    Signal(r"\bväljatöötamiskavatsus", 5, "väljatöötamiskavatsus"),
    Signal(r"\bvtk\b", 4, "VTK"),
    Signal(r"\barengukava", 4, "arengukava"),
    Signal(r"\bstrateegia", 4, "strateegia"),
    Signal(r"\beelnõu", 3, "eelnõu"),
    Signal(r"\bseadus", 2, "seadus"),
    Signal(r"\bmäärus", 2, "määrus"),
    Signal(r"\bdirektiiv", 2, "direktiiv"),
    Signal(r"\bettepanek", 1, "ettepanek"),
    Signal(r"\bkonsultatsioon", 1, "konsultatsioon"),
)

#: Lines that are a document type, not a title. «Seletuskiri» is what the
#: file is, not what the Matter is about.
TITLE_TYPE_ONLY = re.compile(
    r"^\s*(?:seletuskiri|kaaskiri|kooskõlastuskiri|eelnõu|lisa\s*\d*|memo|protokoll|"
    r"kiri|teatis|pöördumine)\s*[.:]?\s*$",
    re.IGNORECASE,
)

#: «Seletuskiri … eelnõu juurde» — the title is what sits between.
TITLE_MEMORANDUM_WRAPPER = re.compile(
    r"^\s*seletuskiri\s+(?P<title>.+?)\s+juurde\s*[.:]?\s*$", re.IGNORECASE
)

#: Mail prefixes stripped from a subject, repeatedly. Estonian clients write
#: VS: and SV:, English ones Re: and Fwd:.
SUBJECT_PREFIXES = re.compile(
    r"^\s*(?:(?:re|fw|fwd|vs|sv|edasi|vastus|aw|wg)\s*:\s*)+", re.IGNORECASE
)

#: A heading candidate is a line this long at most; anything longer is prose.
TITLE_MAX_LENGTH = 220
TITLE_MIN_LENGTH = 12
#: How far into a document a heading may sit to count as its formal title.
TITLE_OPENING_WINDOW = 2500

#: Lines that address somebody rather than name the subject.
TITLE_SALUTATION = re.compile(r"^\s*(?:lp\.?|lugupeetud|austatud|tere)\b", re.IGNORECASE)

#: Verbs of sending and asking, and the connectives of a sentence. A line
#: carrying one is prose that mentions an act, not the act's heading.
TITLE_PROSE_CUES = re.compile(
    r"\b(?:saadame|edastame|esitame|teatame|palume|palun|ootame|soovime|lisame|"
    r"anname teada|mis on|on registreeritud|registreeritud|seoses|vastavalt|käesolevaga|"
    r"kohta|muudetakse|täpsustatakse|sätestatakse|kehtestatakse|tunnistatakse|"
    r"nähakse ette|on koostatud|on saadetud)\b",
    re.IGNORECASE,
)
TITLE_PROSE_PENALTY = 8

#: What a covering letter appends to a draft's name to say why it was sent.
#: Removed from the end of a heading and from nowhere else.
TITLE_PURPOSE_SUFFIX = re.compile(
    r"[\s—–-]+(?:kooskõlastamiseks|arvamuse (?:avaldamiseks|andmiseks|esitamiseks)|"
    r"seisukoha (?:kujundamiseks|andmiseks)|tutvumiseks|teadmiseks|kommenteerimiseks|"
    r"ettepanekute esitamiseks)\s*$",
    re.IGNORECASE,
)

#: A line that is a list entry or a numbered section rather than a heading.
#:
#: A covering letter ends «Lisad: 1. eelnõu, 2. seletuskiri», and every word in
#: that list names something the letter is *not*. A draft's own «§ 1.» is where
#: its body starts. Either one ends the title block: what follows a list or a
#: section number is not a document saying what it is (docs/adr/0080 §1).
HEAD_LIST_ENTRY = re.compile(
    r"^\s*(?:(?:lisa|lisad|manus|manused)\b\s*\d*\s*[:.)\-–—]|\d+\s*[.)]\s|[-–—•*]\s|§)",
    re.IGNORECASE,
)

#: How much of one line or message subject is read for what it names. A heading
#: is a few dozen words at most; an unbroken line of thousands of characters is
#: not one, and the word patterns below cost the square of its length.
HEAD_TEXT_LIMIT = 400

#: How many lines of a document's opening may belong to its title block.
#:
#: A letterhead, an addressee, a reference line or two and a heading. Twelve is
#: generous for that and short enough that a table of rows is not read as one.
HEAD_MAX_LINES = 12

#: The «Lisa 2.» an annex writes on its own front page, removed from the front
#: of that annex's own head line and from nowhere else.
#:
#: The two cases look identical and are opposites. In a covering letter «Lisa
#: 2. määruse eelnõu» is one entry in a list of what was enclosed, and reading
#: it as the letter's type is the false positive this whole reader exists to
#: avoid. On the annex itself the same words are its title page. What separates
#: them is which document the line is written on, so the prefix is stripped
#: only where `SourceDocument.is_annex` already says this file is one — and on
#: everything else a list entry stays refused outright.
HEAD_ANNEX_PREFIX = re.compile(r"^\s*(?:lisa|manus)\s*\d*\s*[.:)\-–—]?\s*", re.IGNORECASE)

#: The shortest line the head reader will look at. Shorter than a title's
#: minimum, because «Määruse eelnõu» is a complete answer about what a file is
#: while being too short to be the Matter's name.
HEAD_MIN_LENGTH = 8


# ---------------------------------------------------------------------------
# Contacts
# ---------------------------------------------------------------------------

#: An e-mail address, with every part bounded.
#:
#: The domain is written as *labels separated by dots* rather than as one
#: character class containing the dot: the second form lets the engine split a
#: long run like `a.a.a.a…` in many ways when no top-level domain follows, and
#: a document with such a run costs time quadratic in its length. The bounds
#: are the real ones — 63 characters per DNS label, 64 for the local part.
EMAIL_ADDRESS = re.compile(r"[A-Za-z0-9._%+\-]{1,64}@(?:[A-Za-z0-9\-]{1,63}\.){1,8}[A-Za-z]{2,24}")

#: Two capitalised words, letters only, Estonian letters included. A person's
#: name in a signature block; deliberately not a general NER.
PERSON_NAME = re.compile(
    r"(?<![\w-])(?P<name>[A-ZÕÄÖÜŠŽ][a-zõäöüšž]{1,}(?:-[A-ZÕÄÖÜŠŽ][a-zõäöüšž]{1,})?"
    r"[ \t]+[A-ZÕÄÖÜŠŽ][a-zõäöüšž]{1,}(?:-[A-ZÕÄÖÜŠŽ][a-zõäöüšž]{1,})?)(?![\w-])"
)

#: Labels that introduce a contact person in a letter.
CONTACT_LABELS = re.compile(
    r"\b(?:kontaktisik|kontakt|koostaja|koostas|koostanud|saatja|lisainfo|lisateave|"
    r"täiendav\w* (?:info|teave)|e-post|e-mail|email|tel(?:efon)?|"
    r"küsimus\w*\s+korral|pöördu\w*|kontakteeru\w*|vastutav\w*)\b\s*[:.]?",
    re.IGNORECASE,
)

#: What closes a letter, and therefore opens its signature block.
SIGNATURE_OPENERS = re.compile(
    r"\b(?:lugupidamisega|parimate soovidega|austusega|tervitades|heade soovidega|"
    r"kind regards|best regards)\b",
    re.IGNORECASE,
)

#: Words that look like a two-word name and are not one.
NOT_A_NAME = frozenset(
    {
        "lugupidamisega",
        "parimate",
        "soovidega",
        "eesti",
        "vabariik",
        "kaubandus",
        "tööstuskoda",
        "ministeerium",
        "euroopa",
        "komisjon",
        "riigikogu",
        "vabariigi",
        "valitsus",
        "seaduse",
        "eelnõu",
        "arvamus",
        "teie",
        "meie",
        "lisa",
        "lugupeetud",
        "austatud",
        "tere",
        "kontakt",
        "kontaktisik",
        "koostaja",
        "tallinn",
        "tartu",
    }
)

#: How far from the end of a document its signature block may start.
SIGNATURE_WINDOW = 900
CONTACT_CONTEXT_BEFORE = 220


# ---------------------------------------------------------------------------
# References
# ---------------------------------------------------------------------------

#: A document number: digits and letters joined by at least one separator.
#: «1-4/26/1234-2», «2-1/26-01234», «7.1-4/2026/1234». Never a bare number
#: and never a date — dates are excluded by the caller.
REFERENCE_NUMBER = r"(?P<ref>\d[0-9A-Za-z]*(?:[./-][0-9A-Za-z]+)+)"

#: «Meie 05.09.2026 nr 1-4/26/1234» / «Teie 04.09.2026 nr 7-1/26/321».
MEIE_TEIE_REFERENCE = re.compile(
    r"\b(?P<who>meie|teie)\b\s{0,8}[:.]?\s{0,8}(?:(?P<date>\d{1,2}\.\d{1,2}\.\d{4})\.?\s{0,8})?"
    r"(?:nr\.?|number|kiri)?\s{0,8}[:.]?\s{0,8}" + REFERENCE_NUMBER,
    re.IGNORECASE,
)

#: «dokumendi nr 1-4/26/1234», «kirja nr …», «reg. nr …», «viide: …».
LABELLED_REFERENCE = re.compile(
    r"\b(?P<label>dokumendi nr|kirja nr|reg\.?\s{0,8}nr|registreerimisnumber|viide|viitenumber|"
    r"toimiku? nr|toimik|nr)\b\.?\s{0,8}[:.]?\s{0,8}" + REFERENCE_NUMBER,
    re.IGNORECASE,
)

#: The words that may stand between an EIS label and the number it introduces:
#: «EIS toimik nr», «EISis registreeritud numbriga». A closed list of stems,
#: each with a bounded Estonian ending.
_EIS_FILLER = (
    r"(?:toimik|dokumend|dokument|number|numbri|nr\.?|viide|viite|viita|"
    r"registreeri|kood|kande)\w{0,6}"
)

#: An explicitly EIS-labelled reference. The grammar of an EIS number is not
#: asserted — the repository holds no verified example of one — so what is
#: captured is «the token after an EIS label», and a date-shaped token is
#: refused by the caller (brief §11).
#:
#: **Every repetition here is bounded, and that is load-bearing** — the spaces
#: of the two patterns above too. The filler
#: was once an unbounded `(?:…\w*\s*)*`, whose alternatives could each swallow
#: the same run of letters in exponentially many ways: a document containing
#: `numbnumbnumb…` and no digits made the engine explore every split and the
#: request never returned. Document text is not ours to trust for shape, so the
#: filler is a bounded number of bounded words (`tests/test_assisted_intake.py`
#: holds the whole scan inside a time budget).
EIS_REFERENCE = re.compile(
    r"\b(?:EIS(?:-?i[a-z]{0,3})?|eelnõude infosüsteem\w{0,8})\b\s{0,8}"
    r"(?:" + _EIS_FILLER + r"\s{1,8}){0,4}"
    r"[:.]?\s{0,8}" + REFERENCE_NUMBER,
    re.IGNORECASE,
)

#: The public EIS host, the only one the specification names
#: (docs/master-specification.md §31.2).
EIS_URL = re.compile(r"https?://(?:www\.)?eelnoud\.valitsus\.ee/[^\s<>()\"']+", re.IGNORECASE)

ANY_URL = re.compile(r"https?://[^\s<>()\"']+")

#: A European Commission document reference.
COM_REFERENCE = re.compile(
    r"\bCOM\s*\(\s*(?P<year>\d{4})\s*\)\s*(?P<number>\d{1,4})(?:\s*final)?\b"
)

#: An EU act number in either order: «(EL) 2024/1234», «2019/1024/EL».
EU_ACT_REFERENCE = re.compile(
    r"(?:\((?:EL|EÜ|EU|EC)\)\s*(?:nr\s*)?\d{4}/\d{1,4}\b|\b\d{4}/\d{1,4}/(?:EL|EÜ|EU|EC)\b)"
)

#: How many links a document may contribute before the rest is noise.
URL_LIMIT = 5
REFERENCE_LIMIT = 8

REFERENCE_LABELS: dict[str, str] = {
    "meie_nr": "Saatja dokumendi nr",
    "teie_nr": "Viide Koja kirjale (Teie nr)",
    "document_nr": "Dokumendi nr",
    "eis": "EIS",
    "eis_url": "EIS link",
    "com": "ELi viide (COM)",
    "eu_act": "ELi õigusakti viide",
    "riigikogu": "Riigikogu menetlus",
    "url": "Link dokumendis",
}


# ---------------------------------------------------------------------------
# Organisations
# ---------------------------------------------------------------------------

#: Estonian case endings a name may carry in running text. The name itself
#: must match in full; only the ending may vary — «Kliimaministeeriumile» is
#: still Kliimaministeerium, «Kliimaamet» is not (docs/adr/0029).
ORGANISATION_SUFFIX = r"(?:i?(?:le|lt|st|ga|ks|ni|na|sse|s|l|d|de|t)?)"

#: An alias this short is an abbreviation whatever its recorded type, and an
#: abbreviation seen in a body is never strong evidence of a sender.
ABBREVIATION_LENGTH = 5

#: The opening block of a letter: letterhead and the address block, at most
#: this long, and never past the line that opens the body.
LETTERHEAD_WINDOW = 900

#: The line on which a letter stops being a header and starts talking: a
#: salutation, or the first sentence of sending or asking.
LETTER_BODY_OPENS = re.compile(
    r"^[ \t]*(?:lp\.?|lugupeetud|austatud|tere|saadame|edastame|esitame|palume|käesolevaga)\b",
    re.IGNORECASE | re.MULTILINE,
)

#: «Saatja:», «From:» — the one context that names a sender outright.
ORGANISATION_SENDER_CUES = re.compile(r"\b(?:saatja|from|koostaja)\s*:", re.IGNORECASE)

#: The number of separate organisations a body may name before mentions stop
#: being listed individually.
ORGANISATION_MENTION_LIMIT = 6
