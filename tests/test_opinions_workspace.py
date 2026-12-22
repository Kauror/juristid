"""Arvamused — the workspace, its two sources, and the boundaries between them.

Three properties matter more than any individual assertion here.

**The sources never merge.** A canonical ``Submission`` says Koda sent an
opinion; an archive letter says the Chamber holds a file. Production has 767 of
the second and none of the first, and a workspace that blurred them to look
fuller would destroy the only distinction that lets anybody count opinions.

**Reading the archive is not a route into the register.** No list row names a
Matter, so a letter filed against a RESTRICTED entry cannot be used to learn its
title or reference.

**Nothing widened.** ``may_read_archive`` decides the Arhiivikirjad tab exactly as it
decides the administrative browse, and a specialist gets neither.
"""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from app.accounts.enums import AuthMode, UserRole
from app.core.enums import Visibility
from app.legacy_import.opinion_archive import OpinionArchiveBatch, OpinionArchiveItem
from app.legacy_import.opinion_binary import OpinionArchiveBinary
from app.legacy_import.opinion_enums import ArchiveLinkBasis
from app.legacy_import.opinion_links import archive_letters_for_matter, link_matter
from app.legacy_import.opinion_search import rebuild_archive_index
from app.submissions.enums import SubmissionKind, SubmissionStatus
from app.submissions.models import Submission, SubmissionRecipient
from tests import factories

pytestmark = pytest.mark.django_db

PASSWORD = "seda-parooli-ei-ole-kusagil-mujal"  # noqa: S105

SENT_URL = reverse("submissions:sent")
ARCHIVE_URL = reverse("submissions:archive")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def shared(settings):
    settings.AUTH_MODE = AuthMode.SHARED_GATE
    settings.SHARED_GATE_PASSWORD = PASSWORD
    settings.DEV_LOGIN_ENABLED = False
    settings.LOGIN_URL = "accounts:choose_persona"
    return settings


def act_as(client, person):
    client.post(reverse("accounts:shared_gate"), {"password": PASSWORD})
    client.post(reverse("accounts:act_as"), {"user_id": str(person.pk)})
    return client


def hold(
    *,
    sha: str = "b" * 64,
    title: str = "Näidiskiri",
    dated: datetime.date = datetime.date(2024, 4, 10),
) -> OpinionArchiveBinary:
    """One held letter. Every string invented; see tests/synthetic_opinions.py.

    ``dated`` is the filename's date, which the projection reads as the letter's
    ``document_date`` and whose year becomes ``source_year``.
    """
    batch = OpinionArchiveBatch.objects.create(
        archive_sha256="a" * 64,
        importer_version="test/0",
        started_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
    )
    binary = OpinionArchiveBinary.objects.create(
        sha256=sha,
        size_bytes=1024,
        mime_type="application/pdf",
        storage_key=f"opinion-archive/{sha[:2]}/{sha[2:4]}/{sha}",
        source_archive_sha256="a" * 64,
        materialized_at=timezone.now(),
    )
    OpinionArchiveItem.objects.create(
        batch=batch,
        archive_sha256="a" * 64,
        archive_relative_path=f"Opinions/{dated.year}/{sha[:8]}-naidis.pdf",
        original_filename="naidis.pdf",
        sha256=sha,
        size_bytes=1024,
        detected_type="application/pdf",
        filename_date=dated,
        filename_recipient="Näidisministeerium",
        filename_title=title,
        binary=binary,
    )
    return binary


def final_evidence(capture, matter, name="arvamus.pdf"):
    """One immutable file on this Matter, to stand as a submission's evidence."""
    return capture(matter, b"%PDF-1.4 synthetic", name, "application/pdf")


def sent_submission(matter, *, evidence, title="Näidisarvamus", when=None, recipient=None):
    """A SENT submission, with the evidence the database insists on.

    ``submissions_sent_requires_timestamp_and_evidence`` is a check constraint,
    not a convention: a sent opinion without immutable final evidence cannot
    exist (ADR 0011). A fixture that set the status directly would be testing a
    row the product can never produce.
    """
    submission = factories.SubmissionFactory(
        matter=matter,
        title=title,
        status=SubmissionStatus.SENT,
        sent_at=when or timezone.now(),
        final_version=evidence,
    )
    if recipient is not None:
        SubmissionRecipient.objects.create(submission=submission, organisation=recipient)
    return submission


# ---------------------------------------------------------------------------
# Saadetud — the canonical list
# ---------------------------------------------------------------------------


def test_the_empty_state_explains_the_boundary_rather_than_a_failed_query(signed_in):
    """Production's actual state, and the one QA will meet first."""
    response = signed_in.get(SENT_URL)

    assert response.status_code == 200
    body = response.content.decode()
    assert "Saadetud arvamusi pole." in body
    # It names why, and it points at where the old letters really are.
    assert "arhiiv" in body.lower()


def test_a_sent_submission_appears_without_anyone_indexing_it(
    signed_in, specialist, capture_evidence
):
    matter = factories.MatterFactory(owner=specialist, title="Näidisteema")
    sent_submission(
        matter,
        evidence=final_evidence(capture_evidence, matter),
        title="Arvamus eelnõu kohta",
    )

    body = signed_in.get(SENT_URL).content.decode()

    assert "Arvamus eelnõu kohta" in body
    assert "Näidisteema" in body


def test_drafts_are_excluded_until_asked_for(signed_in, specialist, capture_evidence):
    """A page headed Saadetud that counted drafts would make the count wrong."""
    matter = factories.MatterFactory(owner=specialist)
    factories.SubmissionFactory(matter=matter, title="Pooleli", status=SubmissionStatus.DRAFT)
    sent_submission(matter, evidence=final_evidence(capture_evidence, matter), title="Valjas")

    default = signed_in.get(SENT_URL).content.decode()
    assert "Valjas" in default
    assert "Pooleli" not in default

    everything = signed_in.get(SENT_URL, {"olek": "KOIK"}).content.decode()
    assert "Pooleli" in everything


def test_a_submission_on_a_restricted_matter_is_listed_for_a_reader_and_not_an_outsider(
    client, reader, administrator, specialist, capture_evidence
):
    """Visibility is inherited, never re-derived on this surface.

    Since docs/adr/0181 a READER sees it; the outsider is an administrator
    without a grant.
    """
    hidden = factories.MatterFactory(owner=specialist, visibility=Visibility.RESTRICTED)
    sent_submission(
        hidden,
        evidence=final_evidence(capture_evidence, hidden),
        title="Piiratud arvamus",
    )

    client.force_login(reader)
    assert "Piiratud arvamus" in client.get(SENT_URL).content.decode()

    client.force_login(administrator)
    body = client.get(SENT_URL).content.decode()

    assert "Piiratud arvamus" not in body
    assert "Saadetud arvamusi pole." in body


def test_year_and_recipient_filters_narrow_the_list(
    signed_in, specialist, organisation, capture_evidence
):
    matter = factories.MatterFactory(owner=specialist)
    sent_submission(
        matter,
        evidence=final_evidence(capture_evidence, matter, "vana.pdf"),
        title="Vana arvamus",
        when=datetime.datetime(2024, 5, 1, tzinfo=datetime.UTC),
    )
    sent_submission(
        matter,
        evidence=final_evidence(capture_evidence, matter, "uus.pdf"),
        title="Uus arvamus",
        when=datetime.datetime(2026, 5, 1, tzinfo=datetime.UTC),
        recipient=organisation,
    )

    by_year = signed_in.get(SENT_URL, {"aasta": "2026"}).content.decode()
    assert "Uus arvamus" in by_year
    assert "Vana arvamus" not in by_year

    by_recipient = signed_in.get(SENT_URL, {"saaja": str(organisation.pk)}).content.decode()
    assert "Uus arvamus" in by_recipient
    assert "Vana arvamus" not in by_recipient


def test_a_bad_year_is_refused_rather_than_silently_emptying_the_list(signed_in):
    """ "Nothing matched" and "we did not run your query" mean opposite things."""
    body = signed_in.get(SENT_URL, {"aasta": "eelmine"}).content.decode()

    assert "Aasta peab olema arv" in body


def test_free_text_matches_a_submission_only_once(signed_in, specialist, capture_evidence):
    """A letter to three ministries is one row, not three."""
    matter = factories.MatterFactory(owner=specialist)
    submission = sent_submission(
        matter,
        evidence=final_evidence(capture_evidence, matter),
        title="Ainulaadne pealkiri",
    )
    for _ in range(3):
        SubmissionRecipient.objects.create(
            submission=submission, organisation=factories.OrganisationFactory()
        )

    body = signed_in.get(SENT_URL, {"q": "Ainulaadne"}).content.decode()

    assert body.count("Ainulaadne pealkiri") == 1


def test_kind_is_shown_so_a_supplementary_letter_is_not_read_as_the_opinion(
    signed_in, specialist, capture_evidence
):
    matter = factories.MatterFactory(owner=specialist)
    submission = sent_submission(
        matter, evidence=final_evidence(capture_evidence, matter), title="Täiendus"
    )
    Submission.objects.filter(pk=submission.pk).update(kind=SubmissionKind.SUPPLEMENTARY_OPINION)

    body = signed_in.get(SENT_URL).content.decode()

    assert "Täiendav arvamus" in body


# ---------------------------------------------------------------------------
# Arhiivikirjad — who may open it
# ---------------------------------------------------------------------------


def test_a_specialist_reads_the_archive_like_any_other_department_lawyer(
    client, shared, specialist
):
    """The department's own outgoing letters are department work product.

    ADR 0042 put SPECIALIST and DEPARTMENT_HEAD in one set that reads
    department-wide, including every RESTRICTED Matter these letters are filed
    onto. A specialist who may open the Matter and may not open the Chamber's
    letter about it was the gap this closes.
    """
    hold(title="Kiri ministeeriumile")
    rebuild_archive_index()
    act_as(client, specialist)

    listing = client.get(SENT_URL).content.decode()
    assert ARCHIVE_URL in listing

    archive = client.get(ARCHIVE_URL)
    assert archive.status_code == 200
    assert "Kiri ministeeriumile" in archive.content.decode()


def test_a_specialist_still_may_not_file_a_letter_onto_a_matter(specialist):
    """Reading the correspondence and asserting what it concerns are two acts.

    The widening is deliberately one-sided: `may_manage_archive_links` and the
    reconciliation queue did not move, so a specialist who can now open every
    historical letter still cannot make the department's claim about which
    Matter it belongs to.
    """
    from app.legacy_import.opinion_access import (
        may_manage_archive_links,
        may_read_archive,
        may_use_opinion_queue,
    )

    assert may_read_archive(specialist)
    assert not may_manage_archive_links(specialist)
    assert not may_use_opinion_queue(specialist)


def test_the_archive_does_not_depend_on_which_door_was_answered(specialist, settings):
    """One set, asked in every mode.

    The old rule widened under the shared gate and narrowed to the
    administrator outside it, which would have taken the archive away from the
    whole department on the day Cloudflare Access replaced the shared password.
    """
    from app.legacy_import.opinion_access import may_read_archive

    for mode in (AuthMode.SHARED_GATE, AuthMode.CLOUDFLARE_ACCESS, AuthMode.NONE):
        settings.AUTH_MODE = mode
        assert may_read_archive(specialist), mode


def test_the_department_head_reads_the_archive_behind_the_shared_gate(client, shared):
    head = factories.DepartmentHeadFactory()
    hold(title="Kiri ministeeriumile")
    rebuild_archive_index()
    act_as(client, head)

    listing = client.get(SENT_URL).content.decode()
    assert ARCHIVE_URL in listing

    response = client.get(ARCHIVE_URL)
    assert response.status_code == 200
    assert "Kiri ministeeriumile" in response.content.decode()


def test_the_archive_tab_labels_its_rows_as_evidence_not_as_sent_opinions(client, shared):
    head = factories.DepartmentHeadFactory()
    hold()
    rebuild_archive_index()
    act_as(client, head)

    body = client.get(ARCHIVE_URL).content.decode()

    # The tab and each row say what they are; the paragraph that explained it
    # is gone (owner, 22.12.2026, choice 5).
    assert "mitte kanoonilised arvamuse kirjed" not in body
    assert "Sidumata" in body


def test_the_archive_tab_never_names_a_matter(client, shared, other_specialist):
    """A held letter must not become a route into a RESTRICTED register entry.

    The department head may read every letter and may not read this Matter. The
    list shows that a relationship exists and stops there; resolving *which*
    Matter is the detail page's job, and it filters.
    """
    head = factories.DepartmentHeadFactory()
    binary = hold()
    hidden = factories.MatterFactory(
        owner=other_specialist,
        visibility=Visibility.RESTRICTED,
        title="Piiratud teema pealkiri",
        reference_year=2026,
        reference_number=999,
    )
    link_matter(binary=binary, matter=hidden, basis=ArchiveLinkBasis.REVIEWED, actor=head)
    rebuild_archive_index()
    act_as(client, head)

    body = client.get(ARCHIVE_URL).content.decode()

    assert "Piiratud teema pealkiri" not in body
    assert "2026_999" not in body
    # The letter's own state is a fact about the letter and is safe.
    assert "Teemaga seotud" in body


def test_the_archive_tab_explains_metadata_only_search(client, shared):
    """Phase 8: a blocked corpus must not read as "Koda never wrote that"."""
    head = factories.DepartmentHeadFactory()
    hold()
    rebuild_archive_index()
    act_as(client, head)

    body = client.get(ARCHIVE_URL).content.decode()

    assert "Kirjade sisu ei ole veel loetud" in body


def test_linked_and_unlinked_are_both_reachable(client, shared, specialist):
    head = factories.DepartmentHeadFactory()
    linked = hold(sha="c" * 64, title="Seotud kiri")
    hold(sha="d" * 64, title="Sidumata kiri")
    matter = factories.MatterFactory(owner=specialist)
    link_matter(binary=linked, matter=matter, basis=ArchiveLinkBasis.REVIEWED, actor=head)
    rebuild_archive_index()
    act_as(client, head)

    only_linked = client.get(ARCHIVE_URL, {"seotud": "jah"}).content.decode()
    assert "Seotud kiri" in only_linked
    assert "Sidumata kiri" not in only_linked

    only_unlinked = client.get(ARCHIVE_URL, {"seotud": "ei"}).content.decode()
    assert "Sidumata kiri" in only_unlinked
    assert "Seotud kiri" not in only_unlinked


def test_the_year_filter_offers_each_year_once(client, shared):
    """One option per year the corpus covers, newest first.

    The list is a *set* of years asked of the database with DISTINCT. It
    inherits the projection's `Meta.ordering`, and Django adds those ordering
    expressions to the SELECT — `document_date`, `created_at` and the primary
    key — so two letters from one year survived DISTINCT as two rows. `sorted()`
    orders integers; it does not deduplicate them, so the control offered one
    option per letter: 768 options over eight years in production (HAF-01).
    """
    head = factories.DepartmentHeadFactory()
    hold(sha="b" * 64, title="Aprillikiri", dated=datetime.date(2024, 4, 10))
    hold(sha="c" * 64, title="Novembrikiri", dated=datetime.date(2024, 11, 3))
    hold(sha="d" * 64, title="Möödunud aasta kiri", dated=datetime.date(2025, 6, 1))
    rebuild_archive_index()
    act_as(client, head)

    response = client.get(ARCHIVE_URL)

    assert response.status_code == 200
    assert response.context["years"] == [2025, 2024]


def test_the_year_filter_says_nothing_to_a_reader_who_may_not_open_the_archive(
    reader, administrator, department_head
):
    """The set projection still starts from `visible_archive`.

    A refused reader must not learn the corpus's date range from a filter
    control, which is why `_archive_years` reads through the authorized queryset
    rather than the manager (ADR 0056). Asserted beside a reader who may, so an
    empty list cannot pass for the wrong reason. Since docs/adr/0181 a READER
    may; the refused reader is an administrator without a grant.
    """
    from app.submissions.workspace_views import _archive_years

    hold(sha="e" * 64, dated=datetime.date(2024, 4, 10))
    rebuild_archive_index()

    assert _archive_years(department_head) == [2024]
    assert _archive_years(reader) == [2024]
    assert _archive_years(administrator) == []


def test_the_archive_tab_offers_no_write_control(client, shared, specialist):
    """Discovery is not filing. The reconciliation surfaces keep their own set."""
    head = factories.DepartmentHeadFactory()
    binary = hold()
    matter = factories.MatterFactory(owner=specialist)
    link_matter(binary=binary, matter=matter, basis=ArchiveLinkBasis.REVIEWED, actor=head)
    rebuild_archive_index()
    act_as(client, head)

    body = client.get(ARCHIVE_URL).content.decode()

    assert reverse("legacy_import:opinion_queue") not in body
    # No filing, no withdrawing, no candidate decision — the write surfaces keep
    # their own reviewer set. (The shell's sign-out form is page furniture and is
    # deliberately not what this asserts about.)
    assert reverse("legacy_import:opinion_archive_link", kwargs={"pk": binary.pk}) not in body
    assert "Seo teemaga" not in body


# ---------------------------------------------------------------------------
# The Matter page
# ---------------------------------------------------------------------------


def test_a_linked_letter_is_visible_from_the_matter_it_concerns(client, shared):
    """The lawyer holding the file was the one person who could not see it."""
    head = factories.DepartmentHeadFactory()
    binary = hold(title="Varasem kiri")
    matter = factories.MatterFactory(owner=head)
    link_matter(binary=binary, matter=matter, basis=ArchiveLinkBasis.REVIEWED, actor=head)
    rebuild_archive_index()
    act_as(client, head)

    # Dokumendid, since the per-Matter Arvamused page was retired. Retiring a
    # surface could not be allowed to take access to these with it, so the
    # section moved rather than going away (docs/adr/0061 §22).
    body = client.get(
        reverse("matters:matter_documents", kwargs={"pk": matter.pk})
    ).content.decode()

    assert "Seotud arhiivikirjad" in body
    assert "Varasem kiri" in body
    # Evidence, never a dispatch record — and said by the structure rather than
    # by a sentence under it: a collapsed section of its own, apart from the file
    # table, whose rows link to the archive rather than to a Submission. The
    # explanatory `cardnote` was one of the four the v2 design removed from the
    # Teema sub-pages, and the sentence itself survives on the Arhiivikirjad tab,
    # where the archive is the whole subject (02-EKRAANID §C, and the test above).
    assert "Koja varasemad kirjad" not in body
    letters = body.split('id="seotud-arhiivikirjad"', 1)[1]
    assert "/haldus/arvamuste-arhiiv/" in letters


def test_a_reader_sees_the_matters_letters_and_an_outsider_sees_none(client, specialist):
    """Since docs/adr/0181 a READER reads the archive, so its letters on a Matter.

    The refusal is now the administrator's without a grant, asserted from both
    directions: the helper returns nothing, and the Matter page does not grow a
    section naming files it may not open (the page itself is a 404).
    """
    head = factories.DepartmentHeadFactory()
    reader = factories.UserFactory(role=UserRole.READER)
    administrator = factories.UserFactory(role=UserRole.ADMINISTRATOR)
    binary = hold()
    matter = factories.MatterFactory(owner=specialist)
    link_matter(binary=binary, matter=matter, basis=ArchiveLinkBasis.REVIEWED, actor=head)

    assert len(archive_letters_for_matter(matter, reader=reader)) == 1
    assert archive_letters_for_matter(matter, reader=administrator) == []

    url = reverse("matters:matter_documents", kwargs={"pk": matter.pk})
    client.force_login(reader)
    assert "seotud-arhiivikirjad" in client.get(url).content.decode()

    client.force_login(administrator)
    body = client.get(url).content.decode()
    # No rows, no count, and no hint that there are any: the section simply does
    # not render (docs/adr/0028, docs/adr/0061 §22).
    assert "Seotud arhiivikirjad" not in body
    assert "seotud-arhiivikirjad" not in body


def test_a_linked_letter_never_reveals_a_matter_its_reader_may_not_open(client):
    """Archive access is about the corpus; it says nothing about a Matter.

    Since docs/adr/0181 nobody reads the corpus and not the Matter: an
    ADMINISTRATOR without a grant reads neither, so the letter itself is refused
    and a RESTRICTED Matter it is filed onto cannot be reached through it; a
    READER reads both.
    """
    head = factories.DepartmentHeadFactory()
    administrator = factories.UserFactory(role=UserRole.ADMINISTRATOR)
    binary = hold()
    restricted = factories.MatterFactory(visibility=Visibility.RESTRICTED)
    link_matter(binary=binary, matter=restricted, basis=ArchiveLinkBasis.REVIEWED, actor=head)

    from app.legacy_import.opinion_access import may_read_archive

    assert not may_read_archive(administrator)

    url = reverse("legacy_import:opinion_archive_detail", kwargs={"pk": binary.pk})
    client.force_login(administrator)
    detail = client.get(url)
    assert detail.status_code == 403
    assert restricted.title not in detail.content.decode()

    client.force_login(factories.UserFactory(role=UserRole.READER))
    assert client.get(url).status_code == 200


def test_one_letter_filed_twice_is_listed_once(shared, specialist):
    """The page lists letters. The same bytes twice is a duplicate, not a second.

    Behind the shared gate, because that is the only mode in which a department
    head reads the corpus at all; outside it the archive is the administrator's,
    and the selector would correctly return nothing.
    """
    head = factories.DepartmentHeadFactory()
    binary = hold()
    matter = factories.MatterFactory(owner=specialist)
    link_matter(binary=binary, matter=matter, basis=ArchiveLinkBasis.REVIEWED, actor=head)
    link_matter(binary=binary, matter=matter, basis=ArchiveLinkBasis.EXACT_BINARY, actor=head)

    assert len(archive_letters_for_matter(matter, reader=head)) == 1


# ---------------------------------------------------------------------------
# The two sources stay apart
# ---------------------------------------------------------------------------


def test_the_archive_tab_creates_no_submission(client, shared, specialist):
    """The whole point: browsing history does not canonicalise it."""
    head = factories.DepartmentHeadFactory()
    binary = hold()
    matter = factories.MatterFactory(owner=specialist)
    link_matter(binary=binary, matter=matter, basis=ArchiveLinkBasis.REVIEWED, actor=head)
    rebuild_archive_index()
    act_as(client, head)

    before = Submission.objects.count()
    client.get(ARCHIVE_URL)
    client.get(SENT_URL)

    assert Submission.objects.count() == before == 0


def test_a_reader_role_reads_the_archive_and_the_submissions_and_an_administrator_neither(
    client, settings
):
    """Signed in directly, because a READER is not a persona any more.

    The shared gate offers only the department's work roles, so this account
    cannot be selected behind it at all (docs/adr/0034) — which is a *stronger*
    guarantee than the one below, and asserted where that rule lives. What is
    still worth proving here is the archive's own rule about the role, and that
    is a property of `request.user` however it got there. So this signs in the
    way a deployment that authenticates individuals does. Since docs/adr/0181
    the READER reads the archive; an administrator without a grant does not.
    """
    settings.AUTH_MODE = AuthMode.NONE
    settings.LOGIN_URL = "accounts:dev_login"
    reader = factories.UserFactory(role=UserRole.READER)
    hold()
    rebuild_archive_index()
    client.force_login(reader)

    assert client.get(ARCHIVE_URL).status_code == 200
    assert client.get(SENT_URL).status_code == 200

    client.force_login(factories.UserFactory(role=UserRole.ADMINISTRATOR))
    assert client.get(ARCHIVE_URL).status_code == 403


def test_a_reader_cannot_be_selected_as_a_persona_at_all(client, shared):
    """And so the case above cannot arise behind the shared gate.

    Since docs/adr/0181 Arvamused is `login_required`: a session that has named
    nobody is sent back to the persona chooser.
    """
    reader = factories.UserFactory(role=UserRole.READER)
    act_as(client, reader)

    assert not client.session.get("_auth_user_id")
    response = client.get(SENT_URL)
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("accounts:choose_persona"))
    assert not response.wsgi_request.user.is_authenticated
