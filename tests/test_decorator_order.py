"""The refusal guard sits outside the method restriction, on every view (HR-16).

`app/core/decorators.py` (`business_write_required`) fixes the composition:
``@login_required`` outermost, then the refusal guard, then
``@require_http_methods``. Placed the other way round, a non-writer who tries the
wrong verb is answered 405 by the method check before the guard ever runs, and a
405 confirms the endpoint exists to exactly the caller who should learn nothing.

Nothing tested the order, so the inverted form was copied into new code (QA26-DUP-14
grew from five sites to nine). The first test walks every module under ``app/`` with
``ast`` and names each ``file:function`` that breaks it; the rest show the answer a
reader and a writer actually get from a few of the routes that were fixed.
"""

from __future__ import annotations

import ast
import pathlib
import uuid

import pytest
from django.urls import reverse

from tests import factories

APP_ROOT = pathlib.Path(__file__).resolve().parent.parent / "app"

# Decorators that answer a disallowed verb with 405.
METHOD_RESTRICTIONS = frozenset(
    {
        "require_http_methods",
        "require_GET",
        "require_POST",
        "require_safe",
        "require_http_methods_once_found",
    }
)

# Guards whose refusal (a 404) must be the answer whatever verb is tried.
REFUSAL_GUARDS = frozenset(
    {"business_write_required", "account_admin_required", "reference_data_required"}
)


def _decorator_name(node: ast.expr) -> str:
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Attribute):
        return target.attr
    if isinstance(target, ast.Name):
        return target.id
    return ""


def order_violations(root: pathlib.Path = APP_ROOT) -> list[str]:
    """Every ``file:function`` whose decorators put a method check or the guard in
    the wrong place. A decorator listed earlier is applied outermost."""
    found: list[str] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        # `from … import require_POST as rp`: the alias is the decorator's name here.
        aliases = {
            alias.asname: alias.name
            for imp in ast.walk(tree)
            if isinstance(imp, ast.ImportFrom)
            for alias in imp.names
            if alias.asname and alias.name in METHOD_RESTRICTIONS | REFUSAL_GUARDS
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            names = [
                aliases.get(name, name)
                for name in (_decorator_name(d) for d in node.decorator_list)
            ]
            where = f"{path.relative_to(root.parent).as_posix()}:{node.lineno}:{node.name}"
            for index, name in enumerate(names):
                if name not in REFUSAL_GUARDS:
                    continue
                outer = names[:index]
                inverted = sorted(METHOD_RESTRICTIONS.intersection(outer))
                if inverted:
                    found.append(f"{where} — {', '.join(inverted)} above {name}")
                if name == "business_write_required" and "login_required" in names[index + 1 :]:
                    found.append(f"{where} — login_required below {name}")
    return found


def test_no_view_lets_the_method_check_answer_before_the_refusal_guard():
    violations = order_violations()
    assert not violations, (
        "Put the refusal guard above (outside) the method restriction, and "
        "@login_required above both — see business_write_required in "
        "app/core/decorators.py:\n  " + "\n  ".join(violations)
    )


def test_the_scan_recognises_an_inverted_view(tmp_path):
    """The walker itself: an inverted view is named, a correct one is not."""
    package = tmp_path / "app"
    package.mkdir()
    (package / "views.py").write_text(
        "@login_required\n"
        "@require_http_methods(['POST'])\n"
        "@business_write_required\n"
        "def inverted(request): ...\n"
        "\n"
        "@login_required\n"
        "@decorators.business_write_required\n"
        "@require_POST\n"
        "def correct(request): ...\n"
        "\n"
        "from django.views.decorators.http import require_POST as only_post\n"
        "@login_required\n"
        "@only_post\n"
        "@business_write_required\n"
        "def aliased(request): ...\n",
        encoding="utf-8",
    )

    assert order_violations(package) == [
        "app/views.py:4:inverted — require_http_methods above business_write_required",
        "app/views.py:15:aliased — require_POST above business_write_required",
    ]


# ---------------------------------------------------------------------------
# What the fixed routes answer
# ---------------------------------------------------------------------------

FIXED_ROUTES = [
    ("register_watch:decide", {"pk": uuid.uuid4()}),
    ("register_watch:dismiss_all", {"pk": uuid.uuid4()}),
    ("register_watch:phrase", {"pk": uuid.uuid4()}),
    ("register_watch:candidate_decide", {"pk": uuid.uuid4()}),
    ("register_watch:agenda_decide", {"pk": uuid.uuid4()}),
    ("register_watch:candidate_audience", {}),
    ("haldus:letters_decide", {"pk": uuid.uuid4()}),
    ("reporting:classification_decide", {"pk": uuid.uuid4()}),
    ("reporting:classification_accept_page", {}),
]


@pytest.mark.django_db
@pytest.mark.parametrize(("name", "kwargs"), FIXED_ROUTES)
@pytest.mark.parametrize("verb", ["get", "put"])
def test_a_reader_gets_the_refusal_whatever_verb(client, name, kwargs, verb):
    client.force_login(factories.ReaderFactory())
    assert getattr(client, verb)(reverse(name, kwargs=kwargs)).status_code == 404


@pytest.mark.django_db
@pytest.mark.parametrize(("name", "kwargs"), FIXED_ROUTES)
@pytest.mark.parametrize("verb", ["get", "put"])
def test_a_writer_still_gets_405_for_a_wrong_verb(client, name, kwargs, verb):
    client.force_login(factories.UserFactory())
    assert getattr(client, verb)(reverse(name, kwargs=kwargs)).status_code == 405


@pytest.mark.django_db
def test_a_writer_still_posts(client):
    """The right verb from a writer reaches the view as before."""
    client.force_login(factories.UserFactory())
    response = client.post(reverse("reporting:classification_accept_page"), {})
    assert response.status_code == 302


@pytest.mark.django_db
def test_a_reader_posting_is_refused_as_before(client):
    client.force_login(factories.ReaderFactory())
    response = client.post(reverse("reporting:classification_accept_page"), {})
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Every route declares the methods it answers (INV-07)
# ---------------------------------------------------------------------------
#
# 39 read views used to run their GET for any verb — POST, PUT, DELETE,
# OPTIONS — while the other routes declared theirs. CSRF still stopped an unsafe
# verb from a browser, but OPTIONS is not CSRF-guarded, and one convention is
# easier to keep than two. A read view is `@require_safe` (GET and HEAD), as the
# downloads already were (tests/test_download_methods.py); a write declares its
# verbs with `@require_http_methods`/`@require_POST`. A class-based view declares
# them by the handlers it defines (`RedirectView`). Walks Django's own resolver,
# never a hand-kept list, so a new route without a declaration fails here.


def declared_methods(callback: object) -> list[str] | None:
    """The verbs a `require_http_methods` layer on ``callback`` admits, or None.

    `require_safe`, `require_GET` and `require_POST` are `require_http_methods`
    with a fixed list, which each wrapper keeps in its closure; `functools.wraps`
    leaves the chain walkable through ``__wrapped__``.
    """
    seen: set[int] = set()
    layer: object | None = callback
    while layer is not None and id(layer) not in seen:
        seen.add(id(layer))
        code = getattr(layer, "__code__", None)
        closure = getattr(layer, "__closure__", None) or ()
        if code is not None:
            for name, cell in zip(code.co_freevars, closure, strict=False):
                if name == "request_method_list":
                    return list(cell.cell_contents)
        layer = getattr(layer, "__wrapped__", None)
    return None


def _all_routes() -> list[tuple[str, object]]:
    from django.urls import URLPattern, URLResolver, get_resolver

    def walk(resolver, namespace=""):
        for pattern in resolver.url_patterns:
            if isinstance(pattern, URLResolver):
                inner = namespace + (f"{pattern.namespace}:" if pattern.namespace else "")
                yield from walk(pattern, inner)
            elif isinstance(pattern, URLPattern):
                yield namespace + (pattern.name or f"<{pattern.pattern}>"), pattern

    # Django's own admin declares its verbs inside `ModelAdmin`, not per route.
    return [(name, p) for name, p in walk(get_resolver()) if not name.startswith("admin:")]


def undeclared_routes() -> list[str]:
    return [
        name
        for name, pattern in _all_routes()
        if getattr(pattern.callback, "view_class", None) is None
        and declared_methods(pattern.callback) is None
    ]


def test_every_route_declares_the_methods_it_answers():
    undeclared = undeclared_routes()
    assert not undeclared, (
        "Declare the verbs: @require_safe on a read view (above @login_required), "
        "@require_http_methods([...]) on a write:\n  " + "\n  ".join(undeclared)
    )


def test_the_method_walk_reads_each_declaration():
    """The walker itself: the decorators, through `login_required`, and none."""
    from django.contrib.auth.decorators import login_required
    from django.views.decorators.http import require_GET, require_POST, require_safe

    def view(request): ...

    assert declared_methods(view) is None
    assert declared_methods(login_required(view)) is None
    assert declared_methods(require_safe(login_required(view))) == ["GET", "HEAD"]
    assert declared_methods(login_required(require_POST(view))) == ["POST"]
    assert declared_methods(require_GET(view)) == ["GET"]


def test_the_walk_reads_a_declaration_that_answers_after_the_lookup():
    """`require_http_methods_once_found` (the «Nihuta kuupäeva» fragment, PK-12)
    declares its verbs like `require_safe` does, and enforces them — but only
    once the ids are found, so an unknown pair is a 404 on every verb."""
    from django.contrib.auth.decorators import login_required
    from django.http import Http404, HttpResponse
    from django.test import RequestFactory

    from app.core.decorators import require_http_methods_once_found

    def lookup(request, pk):
        if pk != "found":
            raise Http404("Ei leitud.")
        return pk

    def view(request, found):
        return HttpResponse(found)

    wrapped = require_http_methods_once_found(["GET", "HEAD"], lookup)(view)
    assert declared_methods(login_required(wrapped)) == ["GET", "HEAD"]

    requests = RequestFactory()
    assert wrapped(requests.get("/"), pk="found").content == b"found"
    refused = wrapped(requests.post("/"), pk="found")
    assert refused.status_code == 405 and refused["Allow"] == "GET, HEAD"
    for make in (requests.get, requests.post, requests.options):
        with pytest.raises(Http404):
            wrapped(make("/"), pk="other")


def _safe_only_routes() -> list[tuple[str, object]]:
    return [
        (name, pattern)
        for name, pattern in _all_routes()
        if declared_methods(pattern.callback) == ["GET", "HEAD"]
    ]


def _refusal_guarded(callback: object) -> bool:
    """Whether a refusal guard wraps the view: it answers its 404 before the verb
    is checked, for a caller it refuses (HR-16, the order tested above)."""
    seen: set[int] = set()
    layer: object | None = callback
    while layer is not None and id(layer) not in seen:
        seen.add(id(layer))
        code = getattr(layer, "__code__", None)
        if code is not None and code.co_qualname.split(".")[0] in REFUSAL_GUARDS:
            return True
        layer = getattr(layer, "__wrapped__", None)
    return False


def _any_url(name: str, pattern) -> str:
    """The route with a well-formed value in each converter; the method check
    answers before anything is looked up, so the values need not exist."""
    kwargs: dict[str, object] = {}
    for key, converter in pattern.pattern.converters.items():
        kind = type(converter).__name__
        kwargs[key] = {
            "UUIDConverter": uuid.uuid4(),
            "IntConverter": 1,
            "SlugConverter": "teemad",
        }.get(kind, "x")
    return reverse(name, kwargs=kwargs)


def test_the_read_views_from_the_audit_are_safe_only():
    """The 39 named by INV-07 (and the redirects beside them) now answer GET and HEAD only."""
    safe = {name for name, _ in _safe_only_routes()}
    expected = {
        "core:home",
        "core:healthz",
        "core:favicon",
        "core:design_tokens",
        "core:release_notes",
        "core:development_status",
        "matters:department",
        "matters:department_changes",
        "matters:my_work",
        "matters:person_work",
        "matters:inbox",
        "matters:matter_list",
        "matters:organisation_choices",
        "matters:matter_detail",
        "matters:matter_position",
        "matters:matter_documents",
        "matters:matter_registers",
        "matters:timeline_page",
        "matters:matter_changes",
        "search:search",
        "search:suggestions",
        "submissions:sent",
        "submissions:archive",
        "submissions:embedded_block",
        "documents:document_detail",
        "documents:document_panel",
        "legacy_import:opinion_queue",
        "legacy_import:opinion_archive_browse",
        "legacy_import:opinion_archive_detail",
        "legacy_import:source_page",
        "legacy_import:review_queue",
        "reporting:classification",
        "reporting:overview",
        "reporting:matters",
        "reporting:activity",
        "reporting:historical",
        "reporting:quality",
        "reporting:submissions",
        "reporting:materials",
        "reporting:metric_rows",
        "reporting:definitions",
        "reporting:export",
        "register_watch:review",
        "intelligence:important_dates",
        "intelligence:effective_dates",
        "intelligence:work_victories",
        "intelligence:important_dates_legacy",
        "intelligence:effective_dates_legacy",
        "intelligence:work_victories_legacy",
    }
    assert expected <= safe, sorted(expected - safe)


@pytest.mark.django_db
@pytest.mark.parametrize("verb", ["post", "put", "patch", "delete", "options"])
def test_every_safe_only_route_refuses_an_unsafe_verb_with_405(client, verb):
    """Every GET/HEAD-only route, as a signed-in writer: 405, and `Allow` says what is.

    Anonymous requests are not the subject: the sign-in middleware answers them
    before any view, whatever the verb."""
    client.force_login(factories.UserFactory())
    wrong = []
    for name, pattern in _safe_only_routes():
        response = getattr(client, verb)(_any_url(name, pattern))
        if response.status_code == 404 and _refusal_guarded(pattern.callback):
            continue  # the guard's refusal, the same for every verb (HR-16)
        if response.status_code != 405 or response["Allow"] != "GET, HEAD":
            wrong.append((name, response.status_code, response.get("Allow")))
    assert not wrong, wrong


@pytest.mark.django_db
def test_get_head_and_htmx_reads_answer_as_before(client, specialist):
    """No change for a reader: the page, its HEAD, and its htmx fragments."""
    client.force_login(specialist)
    matter = factories.MatterFactory(owner=specialist)
    page = reverse("matters:matter_detail", kwargs={"pk": matter.pk})

    get = client.get(page)
    head = client.head(page)

    assert get.status_code == 200
    assert head.status_code == 200
    assert head.content == b""
    for name in ("matters:matter_list", "matters:my_work", "search:search", "reporting:dashboard"):
        assert client.get(reverse(name)).status_code == 200, name
        assert client.get(reverse(name), headers={"HX-Request": "true"}).status_code == 200, name
    export = client.get(reverse("reporting:export", kwargs={"slug": "teemad"}))
    assert export.status_code == 200
    assert export["Content-Type"].startswith("text/csv")
    redirect = client.get(reverse("intelligence:work_victories"))
    assert redirect.status_code == 302
