"""Canonical, deterministic automation handlers (router registration is external).

POST /automation/WF-01..WF-14 accepts only {event, journey_id, data}.
All requests use the AI webhook HMAC protocol and durable atomic receipts.
WF-01 candidate.registered: candidate_id; WF-02 psychometric.submitted:
traits/aptitude/interests score maps and fit_score; WF-03 role.selected: role_id.
WF-04 jd.scored: stage_attempt_id, seq, score, jd_def_id.
WF-06 interview.assign: empty data; WF-07 interview.scored:
stage_attempt_id, seq, score, scenario_id.
WF-05/08 learning.assign: stage_attempt_id (optional; latest current stage).
WF-09 learning.completed: plan_id, progress [{item_id, progress_pct}], quiz_passed;
retry.requested: plan_id. Completion uses persisted item hours, never claimed hours.
WF-10 readiness.requested and WF-11 jobs.requested accept empty data.
WF-12 dispatch.requested, WF-13 nudge.requested and WF-14 workflow.failed accept
empty data. journey_id is required: null for WF-01, nullable for WF-14,
non-null for all other workflows.

No AI role recommendations, provider learning enrollment, job matching, messaging,
or external delivery are implemented: these return explicit pending/blocked status.
Module selection is deterministic catalogue order, not personalized AI planning.
No caller payload, transcript, contact data or free-text errors enter event_log.
Receipts retain only generic responses. Apply migration 0003 before use; v1-only
init_db is insufficient. Alembic autogenerate metadata wiring is coordinator-owned.
"""
