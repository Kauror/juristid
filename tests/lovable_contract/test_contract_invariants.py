"""The contract suite's cheap invariants (audit §D.4): no database, milliseconds.

* I-6 — the oracle is independent of the engine it checks.
* I-7 — the contract fixtures hold synthetic data only.
* LC-R1 (static part) — the synchronisation's transport can only read.
"""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path

import pytest

from app.legacy_import import lovable_source
from app.legacy_import.lovable_source import HttpTransport, SourceConfig, SourceError

HERE = Path(__file__).resolve().parent
#: The oracle and its vocabulary moved into the application in r98 so the repeatable parity
#: verifier can use them; they are guarded where they now live.
ORACLE_DIR = HERE.parents[1] / "app" / "legacy_import" / "parity"
ORACLE_SIDE = ("oracle.py", "vocabulary.py")
#: The only `app` modules the oracle side may import: its own package.
OWN_PACKAGE = "app.legacy_import.parity"


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            found.add(base)
            found.update(f"{base}.{alias.name}" for alias in node.names)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name | ast.Attribute)
            and getattr(node.func, "id", getattr(node.func, "attr", ""))
            in ("__import__", "import_module")
        ):
            found.add("<dynamic import>")
    return found


@pytest.mark.parametrize("name", ORACLE_SIDE)
def test_the_oracle_imports_nothing_from_the_engine_or_the_domain(name):
    """I-6: the oracle (and the vocabulary it reads) import nothing from `app`.

    Contract: audit §D.2 — «It must NOT import `lovable_sync` or
    `lovable_reading`». Stricter on purpose: no `app.` module at all, so neither
    the engine's helpers nor a domain service can lend the oracle its answer;
    Juristid's rows are read through the model registry."""
    imported = _imports(ORACLE_DIR / name)
    assert "<dynamic import>" not in imported
    outside = {
        m
        for m in imported
        if (m == "app" or m.startswith("app.")) and not m.startswith(OWN_PACKAGE)
    }
    # `from app.legacy_import import parity`-style parents are fine only as the package path
    outside -= {"app", "app.legacy_import"}
    assert not outside, imported
    assert not {m for m in imported if "lovable_sync" in m or "lovable_reading" in m}


#: The rest of the parity check (r101, INTA-07): the verifier and the fresh-read mode. They may
#: read the reading and the report rows, but never borrow a planning rule, a reading rule or an
#: import helper. The fresh mode's ONE dependency on the synchronisation — its read-only,
#: allowlisted reader `lovable_source` — is named here, so it is a stated limit (ADR 0238
#: «r101»), not a hidden one: a defect in that reader reaches both sides alike.
PARITY_MODULES = {
    ORACLE_DIR / "verifier.py": frozenset(),
    # r104 (J-15): the read-only evidence queries — SQL over the tables, nothing borrowed.
    ORACLE_DIR / "evidence.py": frozenset(),
    ORACLE_DIR.parent / "management" / "commands" / "lovable_parity_evidence.py": frozenset(),
    ORACLE_DIR.parent / "parity_fresh.py": frozenset(
        {"app.legacy_import.lovable_source", "app.legacy_import.lovable_sync_models"}
    ),
}
ENGINE_MODULES = ("lovable_sync", "lovable_reading", "lovable_pilot", "lovable_diagnostics")


@pytest.mark.parametrize("path", sorted(PARITY_MODULES), ids=lambda p: p.name)
def test_the_parity_modules_borrow_nothing_from_the_engine(path):
    """I-6 extended (INTA-07): nothing but the oracle package and the named reader."""
    imported = _imports(path)
    assert "<dynamic import>" not in imported
    allowed = PARITY_MODULES[path]
    outside = {
        m
        for m in imported
        if (m == "app" or m.startswith("app."))
        and not m.startswith(OWN_PACKAGE)
        and m not in {"app", "app.legacy_import"}
        and not any(m == a or m.startswith(f"{a}.") for a in allowed)
    }
    # `from app.legacy_import import lovable_source` is recorded as both the package and the
    # module: the module is what counts.
    outside -= {f"app.legacy_import.{name}" for name in ("parity",)}
    assert not outside, sorted(outside)
    for engine in ENGINE_MODULES:
        assert not {m for m in imported if engine in m.split(".")}, (engine, sorted(imported))


#: The fresh mode's second path (r103 PK-14, INTA-07 (3)): the functions that count the
#: source's rows and compare them with the reading. They may use the transport they are given
#: and the oracle package; never the reader they check.
RAW_CROSS_CHECK = (
    "_raw_counts",
    "_reading_counts",
    "count_drift",
    "fields_reached",
    "unverifiable",
)


def _function(path: Path, name: str) -> ast.FunctionDef:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    assert found, name
    return found[0]


@pytest.mark.parametrize("name", RAW_CROSS_CHECK)
def test_the_raw_cross_check_never_reads_through_the_reader_it_checks(name):
    """I-6 for the second path: no `lovable_source` name at all inside it — not `_read_cohort`,
    not `_select`, not `only_columns`, not the allowlists — so a defect in the reader cannot
    reach the count it is compared with. The transport's own `select` is the only source call."""
    fresh = ORACLE_DIR.parent / "parity_fresh.py"
    body = _function(fresh, name)
    names = {n.id for n in ast.walk(body) if isinstance(n, ast.Name)}
    assert "lovable_source" not in names, name
    called = {
        n.func.attr
        for n in ast.walk(body)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "transport"
    }
    assert called <= {"select"}, (name, called)


def test_the_raw_cross_check_covers_every_snapshot_table_with_key_columns_only():
    """Every table the reading holds rows of is counted again; the second path asks only for
    key columns, all on the reader's allowlist (it adds no access and copies no value)."""
    from app.legacy_import import parity_fresh

    assert set(parity_fresh.RAW_TABLES) == set(lovable_source.TABLES)
    asked = {
        "topic": parity_fresh.RAW_TOPIC,
        **parity_fresh.RAW_CHILDREN,
        "topic_stage_link": parity_fresh.RAW_LINK,
    }
    for table, columns in asked.items():
        assert lovable_source.allowlisted(table, columns), table
        assert set(columns) <= {"id", "topic_id", "prev_topic_id", "next_topic_id"}, table
    # Each child table's rows reach the compared fields that read that child, and no other.
    assert parity_fresh.fields_reached("topic") is None
    assert parity_fresh.fields_reached("topic_commencement") == {"commencements"}


def test_the_import_scan_sees_a_forbidden_import(tmp_path):
    """I-6 has teeth: the scan reports an engine import in any of its forms."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        "from app.legacy_import import lovable_sync\n"
        "import app.legacy_import.lovable_reading as r\n"
        "importlib.import_module('x')\n",
        encoding="utf-8",
    )
    found = _imports(probe)
    assert "app.legacy_import.lovable_sync" in found
    assert "app.legacy_import.lovable_reading" in found
    assert "<dynamic import>" in found


#: A topic number of a real register year (2000–2098 or 2100+): synthetic ones
#: use 1999 or 2099 only (audit §D.1 rule 3).
REAL_LOOKING_REFERENCE = re.compile(r"(?<![\d-])(?!1999_|2099_)((?:19|20|21)\d\d)_\d{1,4}(?!\d)")
UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
SYNTHETIC_UUID_PREFIX = "00000000-0000-0000-"
#: Where a person's name is written: as a keyword argument or a dict key.
NAME_KEYS = frozenset({"vastutaja", "uus_vastutaja", "display_name", "owner_raw", "kellele_nimi"})
#: Where a year is written as a number.
YEAR_KEYS = frozenset({"year", "reference_year", "aasta"})
SYNTHETIC_YEARS = (1999, 2099)


def _contract_files() -> list[Path]:
    here = (p for p in HERE.glob("*.py") if p.name != Path(__file__).name)
    return sorted([*here, *(ORACLE_DIR / name for name in ORACLE_SIDE)])


def _text_of(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def violations(source: str) -> list[str]:
    """Everything in ``source`` that looks like real data (I-7)."""
    found: list[str] = []
    tree = ast.parse(source)

    def name(value: ast.AST, where: str) -> None:
        text = _text_of(value)
        if text and not text.endswith("Näidis"):
            found.append(f"{where}: name {text!r}")

    def year(value: ast.AST, where: str) -> None:
        if (
            isinstance(value, ast.Constant)
            and isinstance(value.value, int)
            and not isinstance(value.value, bool)
            and 1900 <= value.value <= 2200
            and value.value not in SYNTHETIC_YEARS
        ):
            found.append(f"{where}: year {value.value}")

    for node in ast.walk(tree):
        text = _text_of(node)
        if text is not None:
            if REAL_LOOKING_REFERENCE.search(text):
                found.append(f"reference in {text[:60]!r}")
            found += [
                f"uuid {u}" for u in UUID.findall(text) if not u.startswith(SYNTHETIC_UUID_PREFIX)
            ]
        if isinstance(node, ast.keyword) and node.arg in NAME_KEYS:
            name(node.value, node.arg)
        if isinstance(node, ast.keyword) and node.arg in YEAR_KEYS:
            year(node.value, node.arg)
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                label = _text_of(key) if key is not None else None
                if label in NAME_KEYS:
                    name(value, label)
                elif label in YEAR_KEYS:
                    year(value, label)
                elif label == "people" and isinstance(value, ast.Dict):
                    for person_key, person in zip(value.keys, value.values, strict=True):
                        if person_key is not None:
                            name(person_key, "people")
                        name(person, "people")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "ref"
            and len(node.args) > 1
        ):
            year(node.args[1], "ref()")
    return found


@pytest.mark.parametrize("path", _contract_files(), ids=lambda p: p.name)
def test_contract_fixtures_hold_synthetic_data_only(path):
    """I-7: no real-looking topic number, no production UUID, no real name, no
    real register year — in strings, keyword arguments and dict literals alike.

    Contract: audit §D.1 rule 3 — topic numbers use the reserved years 1999 or
    2099; Lovable ids are the invented `00000000-0000-0000-…` form; every person
    a scenario names is invented and carries the «Näidis» surname."""
    assert violations(path.read_text(encoding="utf-8")) == []


def test_the_world_names_only_invented_people():
    """I-7: the world's people are invented (`world.PEOPLE`)."""
    from tests.lovable_contract import world

    assert world.PEOPLE and all(name.endswith(" Näidis") for name in world.PEOPLE)
    assert str(world.YEAR) in ("1999", "2099")
    assert world.source_id(world.ref(7)).startswith(SYNTHETIC_UUID_PREFIX)


@pytest.mark.parametrize(
    "source",
    [
        'x = "vt 2031_7"',
        'x = "Jätkub teemana 2031_12."',
        'x = "id 3f2b1c4d-1111-4222-8333-444455556666"',
        'lovable_row(r, vastutaja="Anna Kask")',
        'row = {"owner_raw": "Anna Kask"}',
        'package = {"people": {"Anna": "Anna Kask"}}',
        "create_matter(title=t, reference_year=2031)",
        'row = {"aasta": 2031}',
        "ref(5, 2031)",
    ],
)
def test_the_synthetic_data_guard_has_teeth(source):
    """I-7 catches a real-looking reference, a production-shaped UUID, a real
    name in a keyword or a dict, and a real register year (invented examples)."""
    assert violations(source)


def test_the_synthetic_data_guard_lets_synthetic_data_through():
    assert (
        violations(
            'x = "2099_12 ja 1999_3, kuupäev 2026-11-12"\n'
            'lovable_row(r, vastutaja="Ava Näidis", aasta=2099)\n'
            'p = {"people": {"Ava Näidis": "Ava Näidis"}}\n'
            "ref(5, 1999)\n"
            "dt.date(2026, 11, 12)\n"
        )
        == []
    )


# ---------------------------------------------------------------------------
# LC-R1, the static part
# ---------------------------------------------------------------------------


def test_the_transport_protocol_can_only_select():
    """LC-R1: the synchronisation's whole interface to Lovable is one read.

    Contract: approval 11.11 §2 «It read Lovable through GET requests only»;
    ADR 0192 §2 (owner rule 02.11: no write is ever sent, not even a probe)."""
    members = {
        name for name, _ in inspect.getmembers(lovable_source.Transport) if not name.startswith("_")
    }
    assert members == {"select"}


class _Recording:
    def __init__(self) -> None:
        self.requests: list[str] = []

    def __call__(self, request, timeout):  # pragma: no cover - must never be reached
        self.requests.append(request.get_method())
        raise AssertionError("a write-shaped request reached the network")


@pytest.mark.parametrize("method", ["POST", "PATCH", "PUT", "DELETE"])
def test_the_http_transport_refuses_every_write_before_the_network(method):
    """LC-R1: POST (other than the sign-in), PATCH, PUT and DELETE are refused
    before a byte is sent (`test_lovable_source_security.py` is the unit; this
    pins the contract's list)."""
    opener = _Recording()
    transport = HttpTransport(
        SourceConfig(
            url="https://naidisprojekt.supabase.co",
            publishable_key="sb_publishable_naidis",
            email="e@x.invalid",
            password="pw-1",  # noqa: S106 - an invented test value
        ),
        opener=opener,
    )
    with pytest.raises(SourceError) as refused:
        transport._request(method, "/rest/v1/topic?id=eq.x", body={}, headers={})
    assert refused.value.code == "NOT_READ_ONLY"
    assert opener.requests == []


def test_the_oracle_decides_alias_evidence_from_the_note_alone():
    """I-6 for J-15 D1: an alias is confirmed by the evidence a person wrote in its note, never by
    anything the synchronisation writes — the oracle reads no state's baseline to confirm, and
    the engine's pairing is not an evidence kind."""
    from app.legacy_import.parity import oracle

    assert "sünk" not in oracle.EVIDENCE_KINDS and "paar" not in oracle.EVIDENCE_KINDS
    source = (ORACLE_DIR / "oracle.py").read_text(encoding="utf-8")
    body = source[source.index("def alias_evidence") : source.index("class OwnerReference")]
    assert "applied" not in body and "LovableSync" not in body


def test_the_evidence_queries_only_read():
    """The production evidence queries are SELECTs in a read-only transaction (J-15)."""
    from app.legacy_import.parity import evidence

    for name, sql in evidence.QUERIES.items():
        head = sql.lstrip().split(None, 1)[0].upper()
        assert head in ("SELECT", "WITH"), name
        for verb in ("INSERT ", "UPDATE ", "DELETE ", "TRUNCATE ", "ALTER ", "DROP ", "CREATE "):
            assert verb not in sql.upper(), (name, verb)
