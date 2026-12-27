"""Plain-python tests of acceptance/r104_part_repinned.py (no Django): python tests/test_r104_repinned.py"""

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "acceptance"))
from r104_part_repinned import DECLARED, catalogue_verdicts, population_verdict

failures = 0


def expect(name, verdicts, want_ok):
    global failures
    ok = all(v for v, _ in verdicts) if isinstance(verdicts, list) else verdicts[0]
    if ok == want_ok:
        print(f"ok    {name}")
    else:
        failures += 1
        print(f"FAIL  {name}: {verdicts}")


def catalogue(mutate=lambda rows: rows):
    rows = [(f"t{i:03d}", "r", True) for i in range(1, DECLARED["readable_tables"] + 1)]
    rows += [(t, "r", False) for t in sorted(DECLARED["withheld"])]
    rows += [("accounts_user_mcp", "v", True)]
    return mutate(rows)


W = DECLARED["withheld"]
expect(
    "the declared shape passes every pin (the withheld tables, the readable ones and the view)",
    catalogue_verdicts(catalogue(), W),
    True,
)
r104 = catalogue()
readable, total = sum(1 for _, _, ok in r104 if ok), len(r104)
expect(
    "the same catalogue under the r104 pins fails (readable = total − 12; 168|180) — the night's F-3",
    (readable == total - 12 or (readable, total) == (168, 180), ""),
    False,
)
expect(
    "code with the r105 12 (accounts_user dropped) fails",
    catalogue_verdicts(catalogue(), W - {"accounts_user"}),
    False,
)
expect(
    "accounts_user readable fails",
    catalogue_verdicts(
        catalogue(lambda r: [(n, k, ok or n == "accounts_user") for n, k, ok in r]), W
    ),
    False,
)
expect(
    "a new undeclared table (unreadable) fails",
    catalogue_verdicts(catalogue(lambda r: r + [("zz_new", "r", False)]), W),
    False,
)
expect(
    "a new undeclared table (readable) fails",
    catalogue_verdicts(catalogue(lambda r: r + [("zz_new", "r", True)]), W),
    False,
)
expect(
    "the view unreadable fails",
    catalogue_verdicts(
        catalogue(lambda r: [(n, k, ok and n != "accounts_user_mcp") for n, k, ok in r]), W
    ),
    False,
)
expect(
    "a second readable view fails",
    catalogue_verdicts(catalogue(lambda r: r + [("zz_view", "v", True)]), W),
    False,
)
expect(
    "a withheld table dropped from the schema fails",
    catalogue_verdicts(catalogue(lambda r: [x for x in r if x[0] != "core_cache"]), W),
    False,
)
expect(
    "no verdict list is ever empty, and an empty catalogue fails",
    (len(catalogue_verdicts([], W)) == 7 and not all(v for v, _ in catalogue_verdicts([], W)), ""),
    True,
)
base = {f"R{i:04d}" for i in range(234)}
night = {"2026_254", "2026_265", "2026_274", "2026_276"}
expect(
    "SENT_2026 234 -> 238, the 4 named by the night's applied «sent» decisions — PASS",
    population_verdict("SENT_2026", base, base | night, night),
    True,
)
expect(
    "234 -> 238 with one unexplained — FAIL",
    population_verdict("SENT_2026", base, base | night, night - {"2026_276"}),
    False,
)
expect(
    "234 -> 233 unexplained — FAIL",
    population_verdict("SENT_2026", base, base - {"R0007"}, night),
    False,
)
expect(
    "234 -> 234 hiding a swap — FAIL (the r104 count pin would pass it)",
    population_verdict("SENT_2026", base, (base - {"R0007"}) | {"2026_254"}, {"2026_254"}),
    False,
)
print(f"RESULT: {'ALL PASS' if failures == 0 else f'{failures} FAILURE(S)'}")
sys.exit(1 if failures else 0)
