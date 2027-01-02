# kit-next: the r104 part of e_r105_readonly.py (§1 withheld tables / reader catalogue, §2 SENT_2026), re-pinned for the NEXT kit.
#
# The r108 kit kept r104's frozen pins: «exactly 12 withheld», «12 exist», «readable = total − 12», «168|180», «sent 2026 = 233».
# Since r106 (#785) they FAIL by design (13 withheld incl. accounts_user; the accounts_user_mcp view; live growth), so the part could
# never go green and its five FAILs were waived by hand every night. Here every pin comes from the DECLARED state of the release
# (DECLARED below = expected-state/<rel>.state; tests/test_kit_declared_numbers.py keeps the two the same), never from what production happens to hold, and SENT_2026 is compared as a
# POPULATION: the Teemad that entered or left since the acceptance baseline must each be named by the night's own records.
#
# Pure functions first (unit-tested by tests/test_r104_repinned.py with plain python, no Django); the glue at the bottom runs inside
# the web container exactly where the r104 block ran (same `check`, `connection`, `opinions`, `transaction` names).
from __future__ import annotations

DECLARED = {
    "withheld": frozenset(
        {
            "accounts_accountcredentialtoken",
            "accounts_authenticationthrottle",
            "accounts_recoverycode",
            "accounts_sharedgatethrottle",
            "accounts_totpdevice",
            "accounts_trustedsigninsource",
            "accounts_user",
            "ai_helpers_positionseen",
            "core_cache",
            "core_recordedfailure",
            "django_session",
            "mcp_access_mcpauthenticator",
            "mcp_access_mcpauthorizationcode",
            "mcp_access_mcpauthorizethrottle",
            "mcp_access_mcpenrolmentlink",
            "mcp_writes_mcptoolcall",
            "register_watch_registernoteseen",
            "reporting_boardsettings",
            "reporting_boardtile",
            "stats_chat_question",
            "version_update_publication",
        }
    ),
    "public_tables": 235,
    "readable_tables": 214,
    "readable_views": frozenset({"accounts_user_mcp"}),
    "relations": (
        215,
        236,
    ),  # (readable, total) over relkind r, p, v, m — what the r104 query prints
}


def catalogue_verdicts(rows, code_withheld, declared=DECLARED):
    """rows: (relname, relkind, select_ok) for every public relation. Returns [(ok, text)] — one per pin, never empty."""
    out = []
    code = frozenset(code_withheld)
    out.append(
        (
            code == declared["withheld"],
            f"db_role.WITHHELD_TABLES is exactly the declared {len(declared['withheld'])}: {len(code)} named, "
            f"missing {sorted(declared['withheld'] - code)}, extra {sorted(code - declared['withheld'])}",
        )
    )
    tables = [(n, ok) for n, k, ok in rows if k in ("r", "p")]
    views = [(n, ok) for n, k, ok in rows if k in ("v", "m")]
    names = {n for n, _ in tables}
    out.append(
        (
            declared["withheld"] <= names,
            f"every declared withheld table exists: missing {sorted(declared['withheld'] - names)}",
        )
    )
    unreadable = {n for n, ok in tables if not ok}
    out.append(
        (
            unreadable == declared["withheld"],
            f"the reader's unreadable tables are exactly the withheld ones: readable-but-withheld "
            f"{sorted(declared['withheld'] - unreadable)}, unreadable-but-not-withheld {sorted(unreadable - declared['withheld'])}",
        )
    )
    out.append(
        (
            len(tables) == declared["public_tables"],
            f"public tables = {len(tables)} (declared {declared['public_tables']})",
        )
    )
    readable_t = sum(1 for _, ok in tables if ok)
    out.append(
        (
            readable_t == declared["readable_tables"],
            f"readable tables = {readable_t} (declared {declared['readable_tables']})",
        )
    )
    readable_v = {n for n, ok in views if ok}
    out.append(
        (
            readable_v == declared["readable_views"],
            f"readable views = {sorted(readable_v)} (declared {sorted(declared['readable_views'])})",
        )
    )
    rel = (sum(1 for _, _, ok in rows if ok), len(rows))
    out.append(
        (
            rel == declared["relations"],
            f"readable|total relations = {rel[0]}|{rel[1]} (declared {declared['relations'][0]}|{declared['relations'][1]})",
        )
    )
    return out


def population_verdict(key, baseline, now, explained):
    """baseline/now/explained: sets of Teema ids. ok iff every Teema that entered or left is explained."""
    entered, left = set(now) - set(baseline), set(baseline) - set(now)
    un_e, un_l = sorted(entered - set(explained)), sorted(left - set(explained))
    ok = not un_e and not un_l
    text = f"{key}: {len(baseline)} -> {len(now)} ({len(entered)} entered, {len(left)} left" + (
        "; each named by the night's own records)"
        if ok
        else f"; UNEXPLAINED entered {un_e} left {un_l})"
    )
    return ok, text


# ------------------------------------------------------------------------------------------------------------------------------
# Glue (inside e_r105_readonly.py, replacing the r104 §1 catalogue block and the EXPECTED_SENT_2026 comparison). It needs:
#   SENT_BASELINE_FILE  the acceptance's «BASELINE SENT_2026_IDS=…» record (ids only), written by the deployment acceptance
#   BASELINE_AT         that record's UTC time; the explanation reads applied sync decisions and native changes after it
# ------------------------------------------------------------------------------------------------------------------------------
GLUE = r"""
from app.mcp_server import db_role as _db_role_n
with _conn104.cursor() as cur:
    cur.execute(
        "SELECT c.relname, c.relkind, has_any_column_privilege(%s, c.oid, 'SELECT') FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm')",
        [READER_ROLE],
    )
    for ok, text in catalogue_verdicts(cur.fetchall(), _db_role_n.WITHHELD_TABLES):
        check(ok, text)

facts_n = opinions.opinion_facts(head)
now_ids = {str(f.matter.matter_id) for f in opinions.sent_between(facts_n, _dt104.date(2026, 1, 1), today104)}
print(f"BASELINE SENT_2026_IDS={','.join(sorted(now_ids))}")
if SENT_BASELINE_FILE:
    base_ids = set(open(SENT_BASELINE_FILE, encoding="utf-8").read().split(","))
    from app.legacy_import.lovable_sync_models import LovableSyncDecision
    from app.submissions.models import Submission
    explained = {str(x) for x in LovableSyncDecision.objects.filter(
        outcome="APPLIED", field__in=("sent", "sent_date"), run__started_at__gte=BASELINE_AT
    ).values_list("state__matter_id", flat=True)}
    explained |= {str(x) for x in Submission.objects.filter(updated_at__gte=BASELINE_AT).values_list("matter_id", flat=True)}
    # J-05: an answered response request is a sent opinion too (opinions.opinion_facts reads MatterResponseDeadline)
    from app.matters.models import MatterResponseDeadline
    explained |= {str(x) for x in MatterResponseDeadline.objects.filter(updated_at__gte=BASELINE_AT).values_list("matter_id", flat=True)}
    check(*population_verdict("SENT_2026", base_ids, now_ids, explained))
"""
