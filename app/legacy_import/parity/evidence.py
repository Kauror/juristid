"""Read-only evidence queries for the parity decisions of 30.11.2026 (J-15, ADR 0238 «r104»).

Two questions the owner's decisions leave to measurement, asked of the database alone — the
newest stored reading (`LovableSyncSnapshot`), the synchronisation states, the Teemad, the
accounts and the pinned aliases — never Lovable, never a write:

* **Who is each Lovable owner name?** (D1 option A) `OWNER_NAMES_SQL` lists every owner name
  in the newest reading with what the *independent* rules answer (a pinned alias and its stated
  evidence, the accounts whose display name folds to it) beside what the synchronisation's own
  pairing says — shown so a person can see it, never counted as evidence. An alias is confirmed
  only by its note («Tõend: <kind>: <reference>», `oracle.EVIDENCE_KINDS`); a name only the
  engine's pairing answers, or whose alias states no evidence, stays UNVERIFIED.
* **How common is «Vastutaja puudub» as the owner?** (D4) `NO_ONE_SQL` counts the Teemad whose
  Lovable owner cell says «no one», by column, and how many still carry it as the former
  owner's name in Juristid — the Teemad the first night after the D4 change rewrites (each one
  counts toward the night's `MAX_CHANGED_MATTERS` breaker). `NO_ONE_TEEMAD_SQL` lists their
  references.

The SQL is the production query (an operator runs it in a read-only transaction); the tests
run the same text over synthetic fixtures and compare it with the oracle's own answers, so
the query and the rule cannot drift apart. Imports nothing from the synchronisation (I-6).
"""

from __future__ import annotations

from typing import Any

from django.db import connection

#: The oracle's name folding (`oracle.name_fold`, docs/adr/0220 §3) in SQL: spacing collapsed,
#: case aside, õäöüšž as oaousz. Upper-case õäöüšž are folded explicitly so a database whose
#: `lower()` leaves non-ASCII letters alone (a C locale) still folds them.
_FOLD = (
    "translate(lower(regexp_replace(btrim(coalesce({0}, '')), '\\s+', ' ', 'g')), "
    "'ÕÄÖÜŠŽõäöüšž', 'oaouszoaousz')"
)


def fold(expression: str) -> str:
    return _FOLD.format(expression)


#: The newest stored reading's topics: (source id, Lovable row), a new topic's bundle over the
#: cohort's (`verifier.view_from_snapshot`).
_TOPICS = """
snap AS (
    SELECT document FROM legacy_import_lovablesyncsnapshot ORDER BY taken_at DESC LIMIT 1
),
bundles AS (
    SELECT b.key AS source_id, b.value -> 'row' AS row, 0 AS priority
    FROM snap, jsonb_each(coalesce(snap.document -> 'cohort', '{}'::jsonb)) AS b
    UNION ALL
    SELECT b.key, b.value -> 'row', 1
    FROM snap, jsonb_each(coalesce(snap.document -> 'new_topics' -> 'cohort', '{}'::jsonb)) AS b
),
topics AS (
    SELECT DISTINCT ON (source_id) source_id, row
    FROM bundles
    WHERE jsonb_typeof(row) = 'object'
    ORDER BY source_id, priority DESC
),
teemad AS (
    SELECT
        t.source_id,
        coalesce(t.row ->> 'nr', '') AS reference,
        btrim(coalesce(t.row ->> 'uus_vastutaja', '')) AS uus,
        btrim(coalesce(t.row ->> 'vastutaja', '')) AS vastutaja,
        m.id AS matter_id,
        m.is_open,
        m.owner_id,
        coalesce(m.former_owner_name, '') AS former_owner_name
    FROM topics t
    LEFT JOIN legacy_import_lovablesyncstate s ON s.source_id::text = t.source_id
    LEFT JOIN matters_matter m ON m.id = s.matter_id AND m.deleted_at IS NULL
)
"""

#: «no one» in an owner cell, folded (`oracle.names_no_one`).
_NO_ONE = "rtrim({0}, '.') = 'vastutaja puudub'"


def _no_one(column: str) -> str:
    return _NO_ONE.format(fold(column))


#: The roles that may hold current work (`oracle.ASSIGNABLE_ROLES`).
_ASSIGNABLE = (
    "u.is_active AND NOT u.is_staff AND NOT u.is_superuser "
    "AND u.role IN ('SPECIALIST', 'DEPARTMENT_HEAD')"
)
#: An alias note that states independent evidence (`oracle.alias_evidence`): «Tõend: <kind>:
#: <reference>», a kind from `oracle.EVIDENCE_KINDS`, three or more visible characters after it.
_EVIDENCE = (
    "length(regexp_replace(coalesce(substring(a.note from "
    "'^\\s*[Tt][ÕõOo][Ee][Nn][Dd]\\s*:\\s*(?:[Kk][Oo][Nn][Tt][Oo]|[Pp][Ee][Rr][Ss][Oo][Nn][Aa][Ll]"
    "|[Ll][Oo][Vv][Aa][Bb][Ll][Ee]|[Oo][Nn][Ee][Nn][Oo][Tt][Ee]|[Dd][Oo][Kk][Uu][Mm][Ee][Nn][Tt])"
    "\\s*:(.*)$'), ''), '\\s', '', 'g')) >= 3"
)

OWNER_NAMES_SQL = f"""
WITH {_TOPICS},
named AS (
    SELECT
        teemad.*,
        CASE WHEN uus <> '' THEN uus ELSE vastutaja END AS owner_name
    FROM teemad
),
names AS (
    SELECT
        {fold("owner_name")} AS name_key,
        min(owner_name) AS name,
        count(*) AS teemad,
        count(*) FILTER (WHERE is_open) AS open_in_juristid,
        count(*) FILTER (WHERE matter_id IS NULL) AS not_synchronised
    FROM named
    WHERE owner_name <> '' AND NOT {_no_one("owner_name")}
    GROUP BY 1
),
aliases AS (
    SELECT
        {fold("a.name")} AS name_key,
        a.user_id,
        CASE WHEN {_EVIDENCE} THEN 'CONFIRMED' ELSE 'UNVERIFIED' END AS evidence,
        a.note
    FROM legacy_import_lovableowneralias a
),
accounts AS (
    SELECT
        {fold("u.display_name")} AS name_key,
        count(*) FILTER (WHERE u.is_active) AS active,
        count(*) FILTER (WHERE {_ASSIGNABLE}) AS assignable
    FROM accounts_user u
    GROUP BY 1
),
pairs AS (
    SELECT
        {fold("s.applied -> 'owner' ->> 'source'")} AS name_key,
        count(DISTINCT s.applied -> 'owner' ->> 'target') AS targets,
        min(s.applied -> 'owner' ->> 'target') AS target
    FROM legacy_import_lovablesyncstate s
    WHERE coalesce(s.applied -> 'owner' ->> 'source', '') <> ''
      AND coalesce(s.applied -> 'owner' ->> 'target', '?') <> '?'
      AND coalesce(s.applied -> 'owner' ->> 'resolved', '') IN ('', 'false')
      AND coalesce(s.applied -> 'owner' ->> 'import_held', '') IN ('', 'false')
    GROUP BY 1
),
answered AS (
    SELECT
        n.*,
        al.evidence AS alias_evidence,
        al.user_id AS alias_user_id,
        coalesce(ac.active, 0) AS active_accounts,
        coalesce(ac.assignable, 0) AS assignable_accounts,
        coalesce(p.targets, 0) AS engine_pair_targets,
        p.target AS engine_pair_target,
        CASE
            WHEN al.evidence = 'CONFIRMED' THEN 'CONFIRMED_ALIAS'
            WHEN al.evidence = 'UNVERIFIED' THEN 'UNVERIFIED_ALIAS'
            WHEN coalesce(ac.active, 0) = 1 AND coalesce(ac.assignable, 0) = 1 THEN 'ACCOUNT'
            WHEN coalesce(ac.active, 0) = 1 THEN 'ACCOUNT_NOT_ASSIGNABLE'
            WHEN coalesce(ac.active, 0) > 1 THEN 'AMBIGUOUS_ACCOUNTS'
            WHEN coalesce(p.targets, 0) = 1 THEN 'PAIR_ONLY_UNVERIFIED'
            ELSE 'NO_ACTIVE_ACCOUNT'
        END AS oracle_answer
    FROM names n
    LEFT JOIN aliases al ON al.name_key = n.name_key
    LEFT JOIN accounts ac ON ac.name_key = n.name_key
    LEFT JOIN pairs p ON p.name_key = n.name_key
)
SELECT
    a.name,
    a.name_key,
    a.oracle_answer,
    a.teemad,
    a.open_in_juristid,
    a.not_synchronised,
    a.alias_evidence,
    au.display_name AS alias_person,
    a.active_accounts,
    a.assignable_accounts,
    a.engine_pair_targets,
    pu.display_name AS engine_pair_person_not_evidence,
    pu.upn AS engine_pair_person_sign_in,
    CASE WHEN a.oracle_answer IN ('UNVERIFIED_ALIAS', 'PAIR_ONLY_UNVERIFIED') THEN (
        SELECT count(*) FROM named t
        WHERE {fold("t.owner_name")} = a.name_key
          AND t.matter_id IS NOT NULL
          AND t.owner_id::text = coalesce(a.alias_user_id::text, a.engine_pair_target)
          AND t.former_owner_name = ''
    ) END AS teemad_verifiable_once_confirmed,
    (
        SELECT count(*) FROM named t
        WHERE {fold("t.owner_name")} = a.name_key
          AND {fold("t.former_owner_name")} = a.name_key
    ) AS teemad_keeping_the_name_as_former_owner
FROM answered a
LEFT JOIN accounts_user au ON au.id = a.alias_user_id
LEFT JOIN accounts_user pu ON pu.id::text = a.engine_pair_target
ORDER BY a.oracle_answer, a.teemad DESC, a.name_key
"""  # noqa: S608 - built from module constants only, no outside value

#: Every pinned alias, with whether its note states independent evidence.
ALIASES_SQL = f"""
SELECT
    a.name,
    {fold("a.name")} AS name_key,
    u.display_name AS person,
    u.is_active AS person_active,
    CASE WHEN {_EVIDENCE} THEN 'CONFIRMED' ELSE 'UNVERIFIED' END AS evidence,
    a.note,
    a.created_at
FROM legacy_import_lovableowneralias a
JOIN accounts_user u ON u.id = a.user_id
ORDER BY 2
"""  # noqa: S608 - built from module constants only, no outside value

NO_ONE_SQL = f"""
WITH {_TOPICS}
SELECT
    count(*) AS lovable_topics,
    count(*) FILTER (WHERE uus = '' AND {_no_one("vastutaja")}) AS no_one_in_vastutaja,
    count(*) FILTER (WHERE {_no_one("uus")}) AS no_one_in_uus_vastutaja,
    count(*) FILTER (
        WHERE uus = '' AND {_no_one("vastutaja")} AND matter_id IS NOT NULL
    ) AS no_one_in_vastutaja_synchronised,
    count(*) FILTER (
        WHERE uus = '' AND {_no_one("vastutaja")} AND is_open
    ) AS no_one_in_vastutaja_open_in_juristid,
    count(*) FILTER (
        WHERE uus = '' AND {_no_one("vastutaja")} AND owner_id IS NOT NULL
    ) AS no_one_in_vastutaja_with_an_owner,
    count(*) FILTER (
        WHERE {_no_one("former_owner_name")}
    ) AS first_night_rewrites_former_name,
    (
        SELECT count(*) FROM matters_matter m
        WHERE m.deleted_at IS NULL AND {_no_one("m.former_owner_name")}
    ) AS all_teemad_with_the_words_as_former_name
FROM teemad
"""  # noqa: S608 - built from module constants only, no outside value

NO_ONE_TEEMAD_SQL = f"""
WITH {_TOPICS}
SELECT reference, is_open, owner_id IS NOT NULL AS has_owner, former_owner_name
FROM teemad
WHERE matter_id IS NOT NULL
  AND ((uus = '' AND {_no_one("vastutaja")}) OR {_no_one("former_owner_name")})
ORDER BY reference
"""  # noqa: S608 - built from module constants only, no outside value

QUERIES: dict[str, str] = {
    "owner_names": OWNER_NAMES_SQL,
    "aliases": ALIASES_SQL,
    "no_one": NO_ONE_SQL,
    "no_one_teemad": NO_ONE_TEEMAD_SQL,
}


def run(name: str) -> list[dict[str, Any]]:
    """One query's rows as dicts. Every query is a single SELECT; production runs them through
    `script` inside a read-only transaction."""
    with connection.cursor() as cursor:
        cursor.execute(QUERIES[name])
        columns = [column.name for column in cursor.description or ()]
        return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def script() -> str:
    """The queries as one psql script an operator runs read-only on production."""
    parts = [
        "-- J-15 parity evidence (ADR 0238 «r104»): read-only, run with psql -v ON_ERROR_STOP=1",
        "BEGIN TRANSACTION READ ONLY;",
    ]
    for name, sql in QUERIES.items():
        parts += [f"\\echo == {name}", sql.strip() + ";"]
    parts.append("ROLLBACK;")
    return "\n".join(parts) + "\n"
