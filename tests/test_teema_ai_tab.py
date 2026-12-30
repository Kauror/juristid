"""The Teema's «AI» tab (owner, 16.12.2026; docs/adr/0255, amendment 16.12.2026).

A switched-on helper's findings are shown on the Teema they are about, with the
same «Kinnita» / «Jäta kõrvale» as Haldus → AI abilised; «Mida koda ütles» is not
among them and fills the opinion's Kokkuvõte instead. No tab while every helper
is off or has nothing for the Teema; a reader sees the findings and decides none;
a finding of another Teema, or of a switched-off helper, is 404. The «Teemad»
crumb above the title is gone. No external model is called.
"""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.ai_helpers import koda_said, switches, valdkond
from app.ai_helpers.enums import Helper, ProposalStatus
from app.ai_helpers.models import OpinionLine, ValdkondProposal
from app.core.enums import Visibility
from app.workflow.enums import Track
from tests import factories
from tests.test_ai_helper_koda_said import _answer as _line_answer
from tests.test_ai_helper_koda_said import _sent
from tests.test_ai_helper_valdkond import _answer

pytestmark = pytest.mark.django_db


def _on(helper: str, enabled: bool = True):
    return switches.update(
        helper, enabled=enabled, matters=[], owners=[], batch_size=20, actor=None
    )


def _tab(matter):
    return reverse("matters:matter_ai", kwargs={"pk": matter.pk})


def _decide(matter, kind, finding):
    return reverse(
        "matters:matter_ai_decide", kwargs={"pk": matter.pk, "helper": kind, "finding": finding.pk}
    )


def _proposal(matter, track=Track.STRATEGY):
    valdkond.run(_on(Helper.VALDKOND), 20, False, _answer([matter], track=track))
    return ValdkondProposal.objects.get(matter=matter)


def test_no_tab_while_every_helper_is_off(client, specialist):
    matter = factories.MatterFactory(owner=specialist)
    client.force_login(specialist)
    page = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})).content.decode()
    assert _tab(matter) not in page
    assert client.get(_tab(matter)).status_code == 404


def test_the_crumb_above_the_title_is_gone(client, specialist):
    matter = factories.MatterFactory(owner=specialist)
    client.force_login(specialist)
    page = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})).content.decode()
    crumbs = page.split('class="matterhead__crumbs"', 1)[1].split("</div>", 1)[0]
    assert ">Teemad<" not in crumbs


def test_a_proposal_shows_on_its_teema_and_a_writer_confirms_it(client, specialist):
    matter = factories.MatterFactory(owner=specialist, title="Kliimaseaduse eelnõu")
    other = factories.MatterFactory(owner=specialist, title="Muu teema")
    proposal = _proposal(matter)
    client.force_login(specialist)

    page = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})).content.decode()
    assert _tab(matter) in page and "1 ettepanek ootab otsust" in page
    # Nothing for the other Teema: no tab there.
    assert (
        _tab(other)
        not in client.get(
            reverse("matters:matter_detail", kwargs={"pk": other.pk})
        ).content.decode()
    )

    tab = client.get(_tab(matter)).content.decode()
    assert "Pealkiri räägib maksudest." in tab and "Kinnita" in tab

    answer = client.post(_decide(matter, "valdkond", proposal), {"otsus": "kinnita"})
    assert answer.status_code == 302 and answer["Location"].startswith(_tab(matter))
    proposal.refresh_from_db()
    matter.refresh_from_db()
    assert proposal.status == ProposalStatus.ACCEPTED and proposal.decided_by == specialist
    assert matter.track == Track.STRATEGY and matter.policy_areas.exists()


def test_a_finding_of_another_teema_is_not_decided_here(client, specialist):
    matter = factories.MatterFactory(owner=specialist)
    other = factories.MatterFactory(owner=specialist)
    proposal = _proposal(matter)
    client.force_login(specialist)
    assert client.post(_decide(other, "valdkond", proposal), {"otsus": "jata"}).status_code == 404
    assert client.post(_decide(matter, "muu", proposal), {"otsus": "jata"}).status_code == 404
    proposal.refresh_from_db()
    assert proposal.status == ProposalStatus.PENDING


def test_a_switched_off_helper_has_no_section_and_decides_nothing(client, specialist):
    matter = factories.MatterFactory(owner=specialist)
    proposal = _proposal(matter)
    _on(Helper.VALDKOND, enabled=False)
    client.force_login(specialist)
    assert client.get(_tab(matter)).status_code == 404
    assert client.post(_decide(matter, "valdkond", proposal), {"otsus": "jata"}).status_code == 404


def test_a_reader_sees_the_findings_and_decides_none(client, reader):
    matter = factories.MatterFactory()
    proposal = _proposal(matter)
    client.force_login(reader)
    tab = client.get(_tab(matter)).content.decode()
    assert "Pealkiri räägib maksudest." in tab
    assert _decide(matter, "valdkond", proposal) not in tab
    assert client.post(_decide(matter, "valdkond", proposal), {"otsus": "jata"}).status_code == 404
    proposal.refresh_from_db()
    assert proposal.status == ProposalStatus.PENDING


def test_an_opinion_line_is_not_on_the_tab_but_in_the_opinions_summary(client, specialist):
    """Owner, 16.12.2026: the line fills the Kokkuvõte; nothing waits on the tab."""
    from app.matters.timeline import submission_milestone

    submission = _sent(owner=specialist)
    type(submission).objects.filter(pk=submission.pk).update(summary="")
    koda_said.run(_on(Helper.KODA_SAID), 5, False, _line_answer(submission))
    line = OpinionLine.objects.get()
    matter = submission.matter
    client.force_login(specialist)
    assert client.get(_tab(matter)).status_code == 404
    assert client.post(_decide(matter, "rida", line), {"otsus": "jata"}).status_code == 404
    submission.refresh_from_db()
    sub = submission_milestone(submission).sub
    assert f"Koda tegi ettepaneku jätta § 3 välja. {koda_said.AI_MARK}" in sub
    listed = client.get(reverse("submissions:sent")).content.decode()
    assert koda_said.AI_MARK in listed


def test_the_opinion_form_says_ai_writes_an_empty_summary_when_told(specialist):
    from app.matters.external_position_forms import KodaOpinionForm

    matter = factories.MatterFactory(owner=specialist)

    def placeholder(on):
        form = KodaOpinionForm(matter=matter, viewer=specialist, ai_will_write=on)
        return form.fields["summary"].widget.attrs["placeholder"]

    assert koda_said.AI_WILL_WRITE not in placeholder(False)
    assert placeholder(True).endswith(f" {koda_said.AI_WILL_WRITE}")


def test_the_teema_page_says_so_only_while_the_helper_is_on(client, specialist):
    matter = factories.MatterFactory(owner=specialist)
    client.force_login(specialist)
    page = reverse("matters:matter_detail", kwargs={"pk": matter.pk})
    assert koda_said.AI_WILL_WRITE not in client.get(page).content.decode()
    _on(Helper.KODA_SAID)
    assert koda_said.AI_WILL_WRITE in client.get(page).content.decode()


def test_chatgpt_gets_the_ai_note_and_the_opinion_file(specialist, settings):
    from app.mcp_server import readers

    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example"

    submission = _sent(owner=specialist)
    type(submission).objects.filter(pk=submission.pk).update(summary="")
    koda_said.run(_on(Helper.KODA_SAID), 5, False, _line_answer(submission))
    submission.refresh_from_db()
    facts = readers._submission(submission, summary_by_ai=bool(koda_said.ai_written([submission])))
    assert facts["summary_written_by_ai"] is True
    assert facts["summary_note"] == readers.AI_SUMMARY_NOTE
    document_id = submission.final_version.document_id
    assert facts["opinion_file"]["url"].endswith(f"?dokument={document_id}#dokument-{document_id}")


def test_a_decided_finding_says_so_instead_of_failing(client, specialist):
    matter = factories.MatterFactory(owner=specialist)
    proposal = _proposal(matter)
    client.force_login(specialist)
    client.post(_decide(matter, "valdkond", proposal), {"otsus": "jata"})
    again = client.post(_decide(matter, "valdkond", proposal), {"otsus": "kinnita"}, follow=True)
    assert valdkond.ALREADY in again.content.decode()


def test_a_restricted_teemas_tab_is_hidden_from_who_may_not_see_it(client, specialist):
    """Helpers never propose for «Piiratud»; were a finding there, the Teema still decides."""
    matter = factories.MatterFactory(owner=specialist, visibility=Visibility.RESTRICTED)
    proposal = ValdkondProposal.objects.create(
        matter=matter, track=Track.DOMESTIC, confidence="h", reason="x"
    )
    _on(Helper.VALDKOND)
    client.force_login(factories.AdministratorFactory())
    assert client.get(_tab(matter)).status_code == 404
    assert client.post(_decide(matter, "valdkond", proposal), {"otsus": "jata"}).status_code == 404
    client.force_login(specialist)
    assert client.get(_tab(matter)).status_code == 200
