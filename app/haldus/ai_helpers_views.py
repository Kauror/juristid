"""Haldus → Integratsioonid → AI abilised (docs/adr/0255).

The three AI helpers' test bed, for a verified technical administrator only (the
same predicate as «AI kasutus»): each helper's switch and scope, its last
changes, «Käivita kohe» for a small run, and what it has prepared. A switched-on
helper's findings are also shown on their own Teema, in its «AI» tab (ADR 0255,
amendment 16.12.2026; `app.ai_helpers.teema`).
"""

from __future__ import annotations

from typing import Any

from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app.accounts import admin_session
from app.accounts.models import User
from app.ai_helpers import runner, spend, switches
from app.ai_helpers.enums import Helper
from app.ai_helpers.models import BATCH_MAX, HelperSwitchChange
from app.core.errors import DomainError
from app.haldus.views import NOT_HERE, _context, _require
from app.register_watch import ai_call

SECTION = "ai_abilised"

#: What each helper does and what it sends to the model, as the page says it.
ABOUT: dict[str, dict[str, str]] = {
    Helper.VALDKOND: {
        "does": (
            "Avatud teemadele, millel puudub valdkond või menetlusliik, pakub mudel välja "
            "valdkonnad (ainult kehtivast loendist) ja menetlusliigi koos põhjenduse ja "
            "kindlusega. Teemale ei kirjutata midagi enne, kui sina kinnitad."
        ),
        "sends": (
            "Teema pealkiri, lühikokkuvõte, õigusakti liik ja saatjate nimed. "
            "Piiratud teemasid ei saadeta."
        ),
    },
    Helper.KODA_SAID: {
        "does": (
            "Saadetud koja arvamusele kirjutab mudel ühe rea sellest, mida koda ütles või "
            "ettepanekuks tegi, ja tsiteerib arvamusest lõigu, mis seda toetab. Tsitaat peab "
            "tekstis sõna-sõnalt olemas olema, muidu rida tagasi lükatakse."
        ),
        "sends": (
            "Saadetud arvamuse tekst ilma e-posti aadresside ja telefoninumbriteta. "
            "Piiratud arvamusi ei saadeta."
        ),
    },
    Helper.BILL_CHANGES: {
        "does": (
            "Avatud teemade eelnõudel Riigikogus ja ministeeriumide dokumendiregistrites "
            "loetakse kaks uusimat eelnõu teksti, "
            "võrreldakse neid sätte kaupa ilma mudelita ja mudel selgitab ainult leitud muudatusi."
        ),
        "sends": (
            "Ainult Riigikogu ja ministeeriumide dokumendiregistrite avalikud eelnõu tekstid. "
            "Loetud tekst on andmed, mitte juhised."
        ),
    },
    Helper.ADDRESSEES: {
        "does": (
            "Saadetud koja arvamusele, millel adressaadid on märkimata, loeb mudel kirjast, "
            "kellele see saadeti. Adressaadid täidetakse ainult siis, kui mudel on kindel, iga "
            "nimi on kirjas sõna-sõnalt ja on täpselt üks asutus eelnõude töölaua loendis; muidu "
            "ei "
            "märgita midagi. Teadmiseks-saajaid ei muudeta."
        ),
        "sends": (
            "Saadetud arvamuse teksti algus ilma e-posti aadresside ja telefoninumbriteta. "
            "Piiratud arvamusi ei saadeta."
        ),
    },
    Helper.POSITIONS: {
        "does": (
            "Avatud teemade Riigikogu eelnõudele esitatud teiste organisatsioonide arvamustest "
            "loeb mudel küsimuste kaupa välja nende seisukohad ja võrdleb neid koja arvamusega. "
            "Iga seisukoht toetub arvamusest sõna-sõnalt leitud lõigule, muidu jäetakse see välja."
        ),
        "sends": (
            "Riigikogus avalikud arvamused ja, kui seal koja oma pole, teema saadetud koja "
            "arvamus, kõik ilma e-posti aadresside ja telefoninumbriteta. "
            "Piiratud arvamusi ei saadeta."
        ),
    },
    Helper.OUTCOMES: {
        "does": (
            "Saadetud koja arvamustest loeb mudel välja koja ettepanekud ja võrdleb neid "
            "ministeeriumi vastuse, Riigikogu eelnõu tekstide, muudatusettepanekute loetelu ja "
            "vastuvõetud õigusaktiga. Iga tulemus toetub allikast sõna-sõnalt leitud lõigule; "
            "tekstide kokkulangevus ei näita, et muudatuse põhjustas koda."
        ),
        "sends": (
            "Saadetud arvamuse tekst ilma e-posti aadresside ja telefoninumbriteta ning "
            "ministeeriumide ja Riigikogu avalikud dokumendid. "
            "Piiratud teemasid ja arvamusi ei saadeta."
        ),
    },
    Helper.PAST_POSITIONS: {
        "does": (
            "Uuele avatud teemale otsitakse järgmisel ööl «Võimalikud seosed» abil kõigi aastate "
            "varasemaid teemasid samal õigusaktil või teemal ning mudel valib nende saadetud "
            "koja arvamustest kuni viis ja ütleb iga kohta, miks see sobib. Jurist saab otsingu "
            "teema AI vahekaardil kohe käivitada. Iga valik toetub arvamusest sõna-sõnalt "
            "leitud lõigule, muidu jäetakse see välja. Piiratud teema arvamuse kohta näidatakse "
            "ainult, et seal on andmeid. Teemale ega arvamustele ei kirjutata midagi."
        ),
        "sends": (
            "Teema pealkiri, lühikokkuvõte ja koja seisukoht ning varasemate arvamuste "
            "kokkuvõtted ja teksti algus, kõik ilma e-posti aadresside ja telefoninumbriteta. "
            "Loetakse ka piiratud teemasid ja arvamusi."
        ),
    },
    Helper.SURVEY_MATCH: {
        "does": (
            "LimeSurveyst loetakse küsimustike numbrid, pealkirjad ja kuupäevad. Küsimustikule, "
            "mida ükski kaasamine veel ei nimeta, pakub mudel samal ajal toimunud lingita "
            "kaasamiste seast sobiva; kinnitades täidetakse selle «Küsimustiku link»."
        ),
        "sends": (
            "Küsimustiku pealkiri ja kuupäevad ning lähedaste kaasamiste teema ja kaasamise "
            "pealkirjad ja kuupäevad. Vastuseid ega vastajaid ei loeta. "
            "Piiratud teemasid ei saadeta."
        ),
    },
}


def _actor_user(request: HttpRequest) -> User:
    if admin_session.administrator_actor(request) is None:
        raise Http404(NOT_HERE)
    user = admin_session.verified_administrator(request)
    if user is None:
        raise Http404(NOT_HERE)
    return user


def _card(helper: str, owners: list[User]) -> dict[str, Any]:
    switch = switches.switch_for(helper)
    saved = switch.pk is not None
    panel = runner.PANELS.get(helper)
    return {
        "key": helper,
        "label": Helper(helper).label,
        "about": ABOUT[helper],
        "switch": switch,
        "matters": " ".join(m.display_reference for m in switch.matters.all()) if saved else "",
        "owner_ids": {str(pk) for pk in switch.owners.values_list("pk", flat=True)}
        if saved
        else set(),
        "changes": list(switch.changes.select_related("actor")[:5]) if saved else [],
        "built": helper in runner.RUNNERS,
        "panel": panel() if panel is not None else None,
        "owners": owners,
    }


@never_cache
@require_http_methods(["GET"])
def ai_helpers(request: HttpRequest) -> HttpResponse:
    _require(request, SECTION)
    runner._load()
    owners = list(User.objects.filter(is_active=True).order_by("display_name"))
    return render(
        request,
        "haldus/ai_helpers.html",
        _context(
            request,
            SECTION,
            cards=[_card(h, owners) for h in Helper.values],
            batch_max=BATCH_MAX,
            now_limit=runner.NOW_LIMIT,
            night_eur=spend.ceiling_eur(),
            night_requests=spend.ceiling_requests(),
            bill_helper=Helper.BILL_CHANGES.value,
            changes_total=HelperSwitchChange.objects.count(),
        ),
    )


def _back(helper: str) -> HttpResponseRedirect:
    return HttpResponseRedirect(reverse("haldus:ai_helpers") + f"#abiline-{helper.lower()}")


@require_http_methods(["POST"])
def save(request: HttpRequest, helper: str) -> HttpResponse:
    """The switch and its scope, as the form posts them; refused values change nothing."""
    _require(request, SECTION)
    if helper not in Helper.values:
        raise Http404(NOT_HERE)
    actor = _actor_user(request)
    try:
        try:
            batch = int(request.POST.get("partii", "") or 0)
        except ValueError as error:
            raise DomainError(f"Partii peab olema arv 1 kuni {BATCH_MAX}.") from error
        owner_ids = [v for v in request.POST.getlist("vastutajad") if v]
        owners = list(User.objects.filter(pk__in=owner_ids, is_active=True))
        if len(owners) != len(set(owner_ids)):
            raise DomainError("Mõnda valitud vastutajat ei leitud.")
        switches.update(
            helper,
            enabled=request.POST.get("sees") == "1",
            matters=switches.resolve_matters(request.POST.get("teemad", "")),
            owners=owners,
            batch_size=batch,
            actor=actor,
        )
        messages.success(request, f"«{Helper(helper).label}» salvestati.")
    except DomainError as refusal:
        messages.error(request, str(refusal))
    return _back(helper)


@require_http_methods(["POST"])
def run_now(request: HttpRequest, helper: str) -> HttpResponse:
    """«Käivita kohe»: one small run (at most `runner.NOW_LIMIT` items) of a helper that is on."""
    _require(request, SECTION)
    if helper not in Helper.values:
        raise Http404(NOT_HERE)
    _actor_user(request)
    if helper == Helper.SURVEY_MATCH:
        from app.ai_helpers import survey_match
        from app.matters import limesurvey

        if not limesurvey.configured():
            # The LimeSurvey login is the nightly jobs' only (register-watch.env).
            messages.info(request, survey_match.AT_NIGHT)
            return _back(helper)
    with ai_call.by_button():
        result = runner.run_one(helper, limit=runner.NOW_LIMIT)
    if result.state == runner.DONE:
        messages.success(
            request,
            f"«{Helper(helper).label}»: vaadati {result.considered}, "
            f"saadeti mudelile {result.sent}, uusi ettepanekuid {result.kept}, "
            f"kontrolli ei läbinud {result.rejected}, ebaõnnestus {result.failed}.",
        )
    else:
        messages.error(request, f"«{Helper(helper).label}» ei käivitunud: {result.state}.")
    return _back(helper)


@require_http_methods(["POST"])
def decide_valdkond(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Kinnita» or «Jäta kõrvale» one Valdkond proposal (docs/adr/0255 §3.1)."""
    from app.ai_helpers import valdkond
    from app.ai_helpers.models import ValdkondProposal

    _require(request, SECTION)
    actor = _actor_user(request)
    proposal = ValdkondProposal.objects.select_related("matter").filter(pk=pk).first()
    if proposal is None:
        raise Http404(NOT_HERE)
    reference = proposal.matter.display_reference or "teema"
    try:
        if request.POST.get("otsus") == "kinnita":
            valdkond.accept(proposal, actor=actor)
            messages.success(request, f"{reference}: ettepanek kinnitati ja lisati teemale.")
        elif request.POST.get("otsus") == "jata":
            valdkond.dismiss(proposal, actor=actor)
            messages.success(request, f"{reference}: ettepanek jäeti kõrvale.")
        else:
            raise DomainError("Tundmatu otsus.")
    except DomainError as refusal:
        messages.error(request, str(refusal))
    return _back(Helper.VALDKOND)


@require_http_methods(["POST"])
def decide_koda_said(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Kinnita» (as written in the box) or «Jäta kõrvale» one opinion line (ADR 0255 §3.2)."""
    from app.ai_helpers import koda_said
    from app.ai_helpers.models import OpinionLine

    _require(request, SECTION)
    actor = _actor_user(request)
    line = OpinionLine.objects.select_related("submission__matter").filter(pk=pk).first()
    if line is None:
        raise Http404(NOT_HERE)
    reference = line.submission.matter.display_reference or "arvamus"
    try:
        if request.POST.get("otsus") == "kinnita":
            koda_said.accept(line, actor=actor, text=str(request.POST.get("rida", line.line)))
            messages.success(request, f"{reference}: rida kinnitati.")
        elif request.POST.get("otsus") == "jata":
            koda_said.dismiss(line, actor=actor)
            messages.success(request, f"{reference}: rida jäeti kõrvale.")
        else:
            raise DomainError("Tundmatu otsus.")
    except DomainError as refusal:
        messages.error(request, str(refusal))
    return _back(Helper.KODA_SAID)


@require_http_methods(["POST"])
def decide_survey_match(request: HttpRequest, pk: Any) -> HttpResponse:
    """«Kinnita» (fills «Küsimustiku link») or «Jäta kõrvale» one survey match (ADR 0255 §3.4)."""
    from app.ai_helpers import survey_match
    from app.ai_helpers.models import SurveyMatch

    _require(request, SECTION)
    actor = _actor_user(request)
    match = SurveyMatch.objects.filter(pk=pk).first()
    if match is None:
        raise Http404(NOT_HERE)
    try:
        if request.POST.get("otsus") == "kinnita":
            survey_match.accept(match, actor=actor)
            messages.success(request, f"Küsimustik {match.survey_id} seoti kaasamisega.")
        elif request.POST.get("otsus") == "jata":
            survey_match.dismiss(match, actor=actor)
            messages.success(request, f"Küsimustiku {match.survey_id} ettepanek jäeti kõrvale.")
        else:
            raise DomainError("Tundmatu otsus.")
    except DomainError as refusal:
        messages.error(request, str(refusal))
    return _back(Helper.SURVEY_MATCH)
