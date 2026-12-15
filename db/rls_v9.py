"""Frozen revision 0009 PostgreSQL policies for service and verified user scopes."""

import importlib
from db.views_v1 import VIEW_DEFINITIONS

ROLE = "current_setting('journey.role', true)"
AUTH = f"{ROLE} IN ('candidate','tpo','mentor')"
STAFF = f"{ROLE} IN ('tpo','mentor')"
CANDIDATE = "nullif(current_setting('journey.candidate', true),'')::uuid"
INSTITUTION = "nullif(current_setting('journey.institution', true),'')::uuid"
ACCOUNT = "nullif(current_setting('journey.account', true),'')::uuid"
SERVICE = f"{ROLE} = 'service'"


def tables():
    return {
        name: table
        for version in range(1, 10)
        for name, table in importlib.import_module(
            f"db.schema_v{version}"
        ).metadata.tables.items()
    }


def condition(table, all_tables):
    name = table.name
    if name == "candidate":
        return f"({ROLE} = 'candidate' AND id = {CANDIDATE}) OR ({STAFF} AND batch_id IN (SELECT id FROM batch WHERE institution_id = {INSTITUTION}))"
    if name == "institution":
        return f"{ROLE} = 'candidate' OR ({STAFF} AND id = {INSTITUTION})"
    if name == "batch":
        return f"{ROLE} = 'candidate' OR ({STAFF} AND institution_id = {INSTITUTION})"
    if name == "journey_account":
        return f"{ROLE} = 'auth' OR ({AUTH} AND id = {ACCOUNT})"
    if name == "journey_event_scope":
        return "journey_id IN (SELECT id FROM journey)"
    if name == "event_inbox":
        return "id IN (SELECT event_id FROM journey_event_scope)"
    # Follow only ownership edges. Role/skill catalogue foreign keys do not
    # confer access to a candidate's assessment, media or delivery records.
    owned = (
        "candidate",
        "journey",
        "stage_attempt",
        "assessment_attempt",
        "interview_attempt",
        "psychometric_result",
        "role_recommendation",
        "learning_plan",
        "job_match",
        "score_review",
        "journey_account",
        "readiness_snapshot",
    )
    for parent in owned:
        for column in table.c:
            for fk in column.foreign_keys:
                if fk.column.table.name == parent:
                    return f'"{column.name}" IN (SELECT "{fk.column.name}" FROM "{parent}")'
    return None


def upgrade_sql():
    result = []
    all_tables = tables()
    shared = {
        "role",
        "skill",
        "role_skill",
        "jd_assessment_def",
        "learning_module",
        "config_threshold",
        "role_profile",
        "assessment_question",
        "llm_configuration",
        "job_posting",
        "job_detail",
        "governance_policy",
    }
    for name, table in all_tables.items():
        scope = condition(table, all_tables)
        read = (
            f"({SERVICE}) OR ({AUTH} AND ({scope}))"
            if scope
            else f"({SERVICE}) OR ({AUTH})" if name in shared else SERVICE
        )
        # Authentication may update its failure/lock counters. Application
        # endpoint checks still constrain all candidate/staff mutations.
        if name == "journey_account":
            read = f"({SERVICE}) OR ({scope})"
        write = read if scope and name not in ("institution", "batch") else SERVICE
        result += [
            f'ALTER TABLE "{name}" ENABLE ROW LEVEL SECURITY',
            f'ALTER TABLE "{name}" FORCE ROW LEVEL SECURITY',
            f'CREATE POLICY journey_read ON "{name}" FOR SELECT USING ({read})',
            f'CREATE POLICY journey_insert ON "{name}" FOR INSERT WITH CHECK ({write})',
            f'CREATE POLICY journey_update ON "{name}" FOR UPDATE USING ({write}) WITH CHECK ({write})',
            f'CREATE POLICY journey_delete ON "{name}" FOR DELETE USING ({write})',
        ]
        if name == "event_log":
            result.append(
                f'CREATE POLICY journey_audit_insert ON "{name}" FOR INSERT WITH CHECK ({AUTH})'
            )
    # PostgreSQL 15 views must execute as the caller to preserve underlying RLS.
    result += [
        f'ALTER VIEW "{name}" SET (security_invoker = true)'
        for name, _ in VIEW_DEFINITIONS
    ]
    return result


def downgrade_sql():
    result = [
        f'ALTER VIEW "{name}" RESET (security_invoker)' for name, _ in VIEW_DEFINITIONS
    ]
    for name in tables():
        for policy in (
            "journey_read",
            "journey_insert",
            "journey_update",
            "journey_delete",
            "journey_audit_insert",
        ):
            result.append(f'DROP POLICY IF EXISTS {policy} ON "{name}"')
        result.extend(
            [
                f'ALTER TABLE "{name}" NO FORCE ROW LEVEL SECURITY',
                f'ALTER TABLE "{name}" DISABLE ROW LEVEL SECURITY',
            ]
        )
    return result
