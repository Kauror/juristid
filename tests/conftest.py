from __future__ import annotations

import zipfile
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date

import pytest
from pytest_django.plugin import DjangoDbBlocker

from app.legacy_import import lovable_sync as _lovable_sync
from tests import factories, reference_baseline, role_harness

# Off unless the W059 prototype job asks for it (tests/role_harness.py).
role_harness.install()

#: The real backup-proof check, bound when the suite starts, before any test
#: could have stubbed it (`lovable_backup_proof_accepted`).
_REAL_BACKUP_PROOF = _lovable_sync.backup_proof_problem

# ---------------------------------------------------------------------------
# The migrated reference-data baseline
# ---------------------------------------------------------------------------
#
# A `django_db(transaction=True)` test flushes every table when it finishes, and
# the rows data migrations seeded — the stage vocabulary, the policy areas,
# their legacy mappings — go with the rest. Nothing re-runs those migrations, so
# without the two pieces below the next test to read canonical reference data
# fails, and whether it does depends only on what ran before it.
#
# pytest-django hides this in the ordinary case by sorting transactional tests
# after every other database test in the same process. That sort is real, and
# the serial suite depends on it; what it does not survive is a second process
# reusing the same database (`--reuse-db` after any transactional run, including
# one `-x` abandoned), or any queue that hands a worker whole files in another
# order (`pytest -n --dist loadfile`, docs/ci-architecture.md).
#
# So the contract is stated where it can be enforced instead: a transactional
# test puts the migrated baseline back when it is done. See
# `tests/reference_baseline.py` for how, and
# `tests/test_reference_data_isolation.py` for the guard that keeps every
# transactional test inside it.


@dataclass
class TestDatabase:
    """The session's test database, while it exists.

    ``live`` is what stops the teardown hook reaching for a database that has
    already been dropped. At the end of a session pytest finalises *everything*
    in one pass — the last item's fixtures, then the session's — and the hook
    below runs after all of it, so on the final test of a run the database is
    gone by the time it is asked to restore anything. That was not theoretical:
    it is an `ERROR at teardown` on whichever transactional test happened to
    come last, and it hides completely in any run that ends with a test needing
    no database, which is most of them.
    """

    blocker: DjangoDbBlocker
    live: bool = True


#: Where that state is kept for the teardown hook, which runs outside any
#: fixture and so cannot ask for it by name.
TEST_DATABASE = pytest.StashKey[TestDatabase]()


@pytest.fixture(scope="session")
def django_db_setup(
    request: pytest.FixtureRequest,
    django_db_setup: None,  # pytest-django's own, wrapped rather than replaced
    django_db_blocker: DjangoDbBlocker,
) -> Generator[None]:
    """Wrap pytest-django's database set-up to own the window it is alive in.

    Overriding a fixture by requesting the same name is pytest-django's own
    documented extension point, and it is the seam that matters here: this
    finaliser runs *before* theirs, which is the last moment the test database
    still exists.

    That window is where the hand-over to the next process happens. Under
    `--reuse-db` the database outlives the session, and a run whose last test
    was transactional — or which `-x` abandoned inside one — would otherwise
    leave it flushed for whoever opens it next. Worse than one bad session: the
    next `--reuse-db` run snapshots what it finds, so a flushed database becomes
    a flushed *baseline*, and the restore has nothing left to restore.
    """
    state = TestDatabase(blocker=django_db_blocker)
    request.config.stash[TEST_DATABASE] = state

    yield

    if request.config.getvalue("reuse_db"):
        with django_db_blocker.unblock():
            reference_baseline.restore_migrated_baseline()
    state.live = False


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Generator[None, object, object]:
    """Restore the migrated baseline after a transactional test tore down.

    A hook wrapper rather than a fixture, because the restore has to happen
    *after* pytest-django's `_django_db_helper` has flushed — and that fixture
    is set up before anything a conftest can declare, so anything a conftest
    declares finalises before it. Wrapping the teardown hook puts this after all
    of the item's fixtures, whatever order they were in, and `finally` keeps it
    there when the test itself errored.

    The same seam ends the sync suites' backup-proof stub
    (`lovable_backup_proof_accepted`): see `_put_the_real_backup_proof_back`.
    """
    try:
        return (yield)
    finally:
        _put_the_real_backup_proof_back()
        state = item.config.stash.get(TEST_DATABASE, None)
        if state is not None and state.live and reference_baseline.uses_real_transactions(item):
            with state.blocker.unblock():
                reference_baseline.restore_migrated_baseline()


@pytest.fixture
def specialist(db):
    return factories.UserFactory()


@pytest.fixture
def other_specialist(db):
    return factories.UserFactory()


@pytest.fixture
def department_head(db):
    return factories.DepartmentHeadFactory()


@pytest.fixture
def reader(db):
    """An authenticated, read-only colleague.

    Since docs/adr/0181 a READER is an authorized internal user: inside
    `ROLES_WITH_BUSINESS_READ`, so it reads every record, and outside
    `ROLES_WITH_BUSINESS_WRITE`, so it changes none. A test asking "may
    somebody who is not authorized see this" wants `administrator` — a real,
    active, authenticated account that reads no business content.
    """
    return factories.ReaderFactory()


@pytest.fixture
def administrator(db):
    return factories.AdministratorFactory()


@pytest.fixture
def superuser(db):
    return factories.AdministratorFactory(is_superuser=True)


@pytest.fixture
def normal_matter(db, specialist):
    return factories.MatterFactory(owner=specialist)


@pytest.fixture
def restricted_matter(db, specialist):
    from app.core.enums import Visibility

    return factories.MatterFactory(owner=specialist, visibility=Visibility.RESTRICTED)


@pytest.fixture
def organisation(db):
    return factories.OrganisationFactory()


@pytest.fixture
def stage(db):
    return factories.StageFactory()


@pytest.fixture
def signed_in(client, specialist):
    """A client signed in as an ordinary specialist."""
    client.force_login(specialist)
    return client


# ---------------------------------------------------------------------------
# An opt-in clock (audit 2026-10-28, E-05)
# ---------------------------------------------------------------------------

#: The day `today` stands for when a test does not choose one: a Wednesday in
#: the middle of a month and a quarter, so «this week», «this month» and «this
#: quarter» all have room on both sides. A rule that changes at a boundary is
#: tested by choosing the boundary, not by hoping the run lands near one.
TEST_TODAY = date(2026, 10, 28)


@pytest.fixture
def today(request: pytest.FixtureRequest) -> date:
    """A fixed day for a test to pass to code that takes `today` explicitly.

    Opt-in and nothing more: no clock is frozen, `timezone.now()` and
    `date.today()` are untouched, and a test that does not ask for this fixture
    behaves exactly as before. Most of the date rules already accept the day
    they reason about (`today=` on the work-item, calendar, lateness and
    intelligence functions), so the seam is the argument, and this is a
    deterministic value to put in it — instead of `date.today()`, which makes a
    band or week assertion depend on the weekday the suite happens to run.

    Choose another day, or several, with indirect parametrisation::

        @pytest.mark.parametrize("today", [date(2026, 11, 1), date(2026, 11, 2)], indirect=True)
        def test_a_week_boundary(today): ...
    """
    chosen: date = getattr(request, "param", TEST_TODAY)
    return chosen


@pytest.fixture
def posix_zip_names(monkeypatch):
    """Read ZIP member names the way Linux does, on whatever host is running.

    ``zipfile`` rewrites the host's ``os.sep`` to ``/`` while parsing a member
    name, so on Windows a stored backslash never reaches the reader and a test
    written around one would hold whether or not the code handles it. The real
    opinions archive stores every member with a backslash, which is why this
    exists. Only the separator rewrite is removed; the null-byte truncation
    done in the same place is a real defence and is kept. On Linux this changes
    nothing, which is the point.
    """
    monkeypatch.setattr(
        zipfile, "_sanitize_filename", lambda name: name.split(chr(0))[0], raising=False
    )


@pytest.fixture
def pdf_bytes():
    """The smallest thing that passes the upload signature check."""
    return b"%PDF-1.4 synthetic evidence"


#: Names a test module holds when it drives a Lovable synchronisation run (its
#: own import, or a helper imported from the sync suites).
_SYNC_RUNNERS = frozenset(
    {"lovable_sync", "run_sync", "_run", "run_next", "sync_admin", "data_sync_requests"}
)


@pytest.fixture(autouse=True)
def lovable_backup_proof_accepted(request):
    """An APPLY run in a sync test names a backup set taken minutes before it, as
    the host script does, but no host has mounted that set into the test: in the
    modules that drive a run (`_SYNC_RUNNERS`, and the contract suite's
    modules), and only there, the verification's
    proof (`lovable_sync.backup_proof_problem`, audit 2026-11-11 DR-05) is taken
    as given. `tests/test_sync_robustness.py` puts the real check back and proves
    it refuses; the set's name and age are still checked everywhere
    (`lovable_sync.backup_set_problem`). A patch of its own, so a test's
    ``monkeypatch.undo()`` does not take it away mid-test; ended for good by the
    teardown hook (`_put_the_real_backup_proof_back`), and every other module
    starts by checking the real check is in force."""
    module = getattr(request, "module", None)
    # The contract suite drives its runs through `World.run`
    # (`tests/lovable_contract/world.py`), so its modules count whatever they import.
    contract = module is not None and module.__name__.startswith("tests.lovable_contract.")
    if module is None or not (contract or _SYNC_RUNNERS & set(vars(module))):
        # Everywhere else the real check is in force, whatever ran before.
        if _lovable_sync.backup_proof_problem is not _REAL_BACKUP_PROOF:
            pytest.fail(
                "lovable_sync.backup_proof_problem is not the real check: an earlier "
                "test left the sync suites' stub (or another stand-in) in place"
            )
        yield
        return

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(_lovable_sync, "backup_proof_problem", _accepted_backup_proof, raising=False)
        yield


def _accepted_backup_proof(*_args: object, **_kwargs: object) -> str:
    """The sync suites' stand-in for `lovable_sync.backup_proof_problem`: no problem."""
    return ""


def _put_the_real_backup_proof_back() -> None:
    """Put the real `lovable_sync.backup_proof_problem` back once *every* fixture
    of a test has finalised (called from the `pytest_runtest_teardown` wrapper).

    The stub's own context is not enough. pytest-django's autouse
    `_template_string_if_invalid_marker` requests `monkeypatch`, so a test's
    ``monkeypatch`` is set up *before* `lovable_backup_proof_accepted` and torn
    down *after* it. A sync test that puts the real check back with its own
    ``monkeypatch.setattr`` (`tests/test_sync_robustness.py`, DR-05) records the
    stub as the value to restore, and restores it after the stub's context has
    already exited: the stub then outlived the test and every later non-sync test
    in the process read it (FULL 46363261490, shard «tests 2», 30.11:
    `tests/test_backup_confidentiality.py`). Restoring here, after the teardown,
    holds whatever order the fixtures were in."""
    if _lovable_sync.backup_proof_problem is not _REAL_BACKUP_PROOF:
        _lovable_sync.backup_proof_problem = _REAL_BACKUP_PROOF


@pytest.fixture
def onenote_backup_set(monkeypatch, tmp_path_factory) -> str:
    """A OneNote apply's recovery point, as the host runner hands it over: a set
    taken minutes before, verified to level 2 with its proof, mounted at
    ``LOVABLE_SYNC_BACKUP_DIR`` and named in ``JURISTID_ONENOTE_BACKUP_SET``
    (audit 2026-11-23 HR-06; `tests/backup_proof.py`). Returns the set's name."""
    from tests.backup_proof import mount_fresh_verified_set

    return mount_fresh_verified_set(monkeypatch, tmp_path_factory.mktemp("backup-sets"))


@pytest.fixture(autouse=True)
def evidence_root(settings, tmp_path_factory):
    """Evidence, derivatives and OneNote source in this test's own directory.

    Three directories rather than one, because keeping them apart is a property
    under test: a backup that omits derivatives must still be a complete backup,
    and that is only checkable if they were never mixed (Stage-2B brief 9, 81).

    ``autouse``, and that keyword is the whole point of this fixture now. It
    used to be opt-in, which meant a test was isolated only if its author
    remembered to ask — and on 2026-08-24 a suite run inside a container built
    from the production image wrote 63 synthetic fixtures into the Chamber's
    real evidence store, through tests that simply did not request it. Storage
    isolation is not a thing to remember; it is the floor.

    Tests that name ``evidence_root`` get the same three subdirectories under it
    they always did, so nothing about them changes.

    A directory of its own rather than the test's ``tmp_path``, which is the one
    thing autouse changed the meaning of: while this was opt-in, only a test
    that asked for storage got these three directories planted in its
    ``tmp_path``. Autouse plants them in *every* test's, including tests that
    use ``tmp_path`` as a scratch tree and mean something by what is in it —
    ``test_the_backup_refuses_a_data_root_with_no_evidence_tree`` passes its
    ``tmp_path`` to the backup script precisely because it holds no ``evidence``
    directory. Somewhere else entirely, per test, is the only version of this
    that is invisible.

    Per test rather than per process, so two tests can never see each other's
    files and a parallel run cannot share a writable tree: ``mktemp`` numbers
    each call, and each xdist worker has its own base directory.
    """
    root = tmp_path_factory.mktemp("juristid-storage")
    settings.EVIDENCE_ROOT = root / "evidence"
    settings.DERIVATIVE_ROOT = root / "derivatives"
    # The third canonical storage class. Left out while this fixture was opt-in,
    # which meant the OneNote page XML a historical-import test writes went to
    # whatever LEGACY_SOURCE_ROOT the settings named — a temporary directory
    # under the test settings, and `/app/legacy-source` under the production
    # ones. Same mount, same failure, one class of evidence further along.
    settings.LEGACY_SOURCE_ROOT = root / "legacy-source"
    # The fourth, and the only one that is not evidence of anything: files a
    # refused form is holding until the save that was refused is retried. It is
    # isolated with the rest because a test that leaves one behind would leak
    # into the next test's file count (app/documents/pending.py).
    settings.PENDING_UPLOAD_ROOT = root / "pending-uploads"
    # Created, not merely named. A deployment's storage roots exist before the
    # process starts — they are bind mounts — and `deployment_readiness` calls a
    # root that is absent a problem, correctly: a container handed an empty
    # directory where a mount should be works perfectly until it is replaced.
    # While this fixture was opt-in, most tests saw the directories
    # `config/test_settings.py` had already made with `mkdtemp`, so nothing
    # noticed. Storage that exists is part of what "isolated" has to mean here.
    for storage_root in (
        settings.EVIDENCE_ROOT,
        settings.DERIVATIVE_ROOT,
        settings.LEGACY_SOURCE_ROOT,
        settings.PENDING_UPLOAD_ROOT,
    ):
        storage_root.mkdir(parents=True, exist_ok=True)
    settings.STORAGES = {
        **settings.STORAGES,
        settings.EVIDENCE_STORAGE_ALIAS: {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
            "OPTIONS": {"location": str(settings.EVIDENCE_ROOT)},
        },
        settings.DERIVATIVE_STORAGE_ALIAS: {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
            "OPTIONS": {"location": str(settings.DERIVATIVE_ROOT)},
        },
        settings.LEGACY_SOURCE_STORAGE_ALIAS: {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
            "OPTIONS": {"location": str(settings.LEGACY_SOURCE_ROOT)},
        },
        settings.PENDING_UPLOAD_STORAGE_ALIAS: {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
            "OPTIONS": {"location": str(settings.PENDING_UPLOAD_ROOT)},
        },
    }
    return root


@pytest.fixture
def capture_evidence(evidence_root):
    """Store one synthetic file as evidence and hand back its version.

    Goes through the real capture service rather than building rows directly,
    so every test that needs a file also exercises the checksum, the storage key
    and the immutability the rest of the system depends on.
    """
    from app.documents.services import add_evidence_version, create_document

    def capture(matter, content: bytes, filename: str, mime_type: str, **kwargs):
        document = create_document(
            matter=matter,
            title=kwargs.pop("title", filename),
            role=kwargs.pop("role", "INCOMING_AUTHORITY"),
            visibility_override=kwargs.pop("visibility_override", ""),
            created_by=kwargs.pop("created_by", None),
        )
        version = add_evidence_version(
            document=document,
            content=content,
            original_filename=filename,
            mime_type=mime_type,
            **kwargs,
        )
        return version

    return capture


@pytest.fixture
def extract():
    """Claim and process one version, the way the worker does."""
    from app.documents.extraction.orchestrator import claim_version, extract_document_version

    def run(version, *, force: bool = True):
        claimed = claim_version(version.pk, force=force)
        assert claimed is not None, "the version could not be claimed"
        return extract_document_version(claimed)

    return run


# ---------------------------------------------------------------------------
# Statistika
# ---------------------------------------------------------------------------


@contextmanager
def built_once(django_db_blocker, build):
    """Build a world once for a whole module, inside a transaction nobody commits.

    ENG-136. The Statistika world took 97 % of its tests' time being built again
    for every test that only reads it. Built here instead, once per module, in an
    outer transaction that is rolled back when the module ends; every test still
    runs inside its own savepoint (pytest-django's ``db``), so whatever a test
    writes is gone before the next one starts, and the world it reads is the
    world as built. What cannot be rolled back is Python state: a test that edits
    one of these objects in memory must fetch its own copy instead.
    """
    from django.db import transaction

    with django_db_blocker.unblock():
        atomic = transaction.atomic()
        atomic.__enter__()
        try:
            built = build()
        except BaseException:
            transaction.set_rollback(True)
            atomic.__exit__(None, None, None)
            raise
        try:
            yield built
        finally:
            transaction.set_rollback(True)
            atomic.__exit__(None, None, None)


@pytest.fixture(scope="module")
def _statistics_world(django_db_setup, django_db_blocker):
    from tests.synthetic_statistics import build_world

    with built_once(django_db_blocker, build_world) as built:
        yield built


@pytest.fixture
def world(db, _statistics_world):
    """The synthetic department the Statistika suite reads.

    One fixture rather than a factory call per test: the metrics are about
    *populations*, and a test that built its own three records would assert
    against a world too small for the buckets that matter — Teadmata aasta, a
    duplicate SHA-256, a file waiting on a scanner (tests/synthetic_statistics.py).

    Built once per module and read by every test in it (`built_once`, ENG-136).
    """
    return _statistics_world


@pytest.fixture
def responsibility_world(world):
    """The shared world plus register-backed responsibility.

    Opt-in, so the existing suite's hand-derived counts stay true. See
    ``tests/synthetic_statistics.add_responsibility_world``.
    """
    from tests.synthetic_statistics import add_responsibility_world

    return add_responsibility_world(world)


@pytest.fixture
def archive_world(world):
    """The shared world plus a small opinions archive.

    Opt-in for the same reason, and because the world *without* it is what the
    empty-archive tests assert against (brief 76).
    """
    from tests.synthetic_statistics import add_archive_world

    return add_archive_world(world)


@pytest.fixture
def reporting_context(world):
    """A context builder bound to the fixture's day.

    reporting_context(world.martin)                    # current year
    reporting_context(world.martin, period="koik")     # everything
    """
    from django.utils import timezone

    from app.reporting.context import ReportingContext, parse_period

    def build(viewer, *, period: str = "koik", **overrides):
        return ReportingContext(
            viewer=viewer,
            period=parse_period(period, world.today),
            today=world.today,
            now=timezone.now(),
            **overrides,
        )

    return build


@pytest.fixture(autouse=True)
def _pillow_bomb_limit_restored() -> Generator[None]:
    """Give every test Pillow's own image-size guard back.

    `configure_image_safety` sets the process-wide ``Image.MAX_IMAGE_PIXELS``
    from the extraction limits, so a test that lowers the limit to 10,000
    pixels left it lowered for whatever ran next on the same worker (the
    favicon tests failed on a shard order that put them after it).
    """
    from PIL import Image

    before = Image.MAX_IMAGE_PIXELS
    yield
    Image.MAX_IMAGE_PIXELS = before


@pytest.fixture(autouse=True)
def _reporting_facts_cache_cleared() -> Generator[None]:
    """Start and end every test with no kept opinion facts (app/reporting/facts_cache.py).

    A test's rows are rolled back, but the process keeps what it cached; the
    version would differ for any test that wrote, and this makes it certain.
    """
    from app.reporting import facts_cache

    facts_cache.clear()
    yield
    facts_cache.clear()
