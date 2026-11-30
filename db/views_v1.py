"""Frozen F2 analytics views for the initial migration. Do not edit after release.

Evolve these definitions in a later version/revision, not by importing application
queries. SQL deliberately uses only SQLite/PostgreSQL common syntax, including
when executed through an Alembic offline connection.

Grains and conventions (build pack F2, E4-E6 and H1):
* funnel: current journey state counts, NOT cumulative historical conversions.
* score trend: one row per stage/cycle, including unfinished (NULL) scores.
* skill gap: role/skill, using only each journey's highest JD cycle (even if
  unfinished). Submitted assessments are normalised to percentages, averaged
  within journey/skill before averaging candidates equally. Required role skills
  with no observations remain NULL, not zero; observed unmapped skills are kept.
  No fallback to old cycles or interview scores. avg_pct is rounded to 1 decimal.
* readiness cohort: latest snapshot by created_at then UUID descending; journeys
  without snapshots are in a NULL band. Stored bands are not recomputed from RI.
* learning effectiveness: one row per plan; progress-weighted item hours and
  baseline versus first later scored cycle of the SAME stage/journey. Pending
  follow-ups/gains and gain per zero hours are NULL. This is association, not
  causal attribution, and does not enforce completion/quiz/cool-off eligibility.
* job engagement: source/channel, with delivery-event counts and rates in [0,1].
  Only sent deliveries contribute to opens/clicks/applications; repeat sends
  count separately. Undelivered matches appear under NULL channel. matched_jobs
  counts candidate/job matches and is not additive across channels. Empty groups
  are absent; rates for a present group with no sends are zero.

Views expose identifiers but no candidate contact details. They do not implement
institution-level access control. UUID tie-breaking is deterministic, not a claim
about which equal-timestamp snapshot was actually taken last.
"""

import sqlalchemy as sa


VIEW_DEFINITIONS = (
    ("vw_funnel_stage", """
        SELECT state, COUNT(*) AS candidates
        FROM journey
        GROUP BY state
    """),
    ("vw_score_trend", """
        SELECT j.id AS journey_id, s.stage, s.cycle_no, s.avg_score,
               s.decision, s.closed_at
        FROM stage_attempt s
        JOIN journey j ON j.id = s.journey_id
    """),
    ("vw_skill_gap", """
        WITH latest_jd AS (
            SELECT s.id, s.journey_id
            FROM stage_attempt s
            WHERE s.stage = 'JD'
              AND NOT EXISTS (
                  SELECT 1 FROM stage_attempt newer
                  WHERE newer.journey_id = s.journey_id
                    AND newer.stage = 'JD' AND newer.cycle_no > s.cycle_no
              )
        ), candidate_skill AS (
            SELECT j.target_role_id AS role_id, j.id AS journey_id,
                   ss.skill_id,
                   AVG(100.0 * ss.score / NULLIF(ss.max_score, 0)) AS pct
            FROM latest_jd s
            JOIN journey j ON j.id = s.journey_id
            JOIN assessment_attempt a ON a.stage_attempt_id = s.id
            JOIN skill_score ss ON ss.assessment_attempt_id = a.id
            WHERE a.submitted_at IS NOT NULL
            GROUP BY j.target_role_id, j.id, ss.skill_id
        ), role_skills AS (
            SELECT role_id, skill_id FROM role_skill
            UNION
            SELECT role_id, skill_id FROM candidate_skill
        )
        SELECT r.role_id, sk.id AS skill_id, sk.name AS skill,
               ROUND(CAST(AVG(c.pct) AS NUMERIC), 1) AS avg_pct,
               COUNT(c.pct) AS candidates
        FROM role_skills r
        JOIN skill sk ON sk.id = r.skill_id
        LEFT JOIN candidate_skill c ON c.skill_id = r.skill_id
          AND (c.role_id = r.role_id OR
               (c.role_id IS NULL AND r.role_id IS NULL))
        GROUP BY r.role_id, sk.id, sk.name
    """),
    ("vw_readiness_cohort", """
        WITH ranked AS (
            SELECT journey_id, band,
                   ROW_NUMBER() OVER (
                       PARTITION BY journey_id ORDER BY created_at DESC, id DESC
                   ) AS position
            FROM readiness_snapshot
        )
        SELECT r.band, COUNT(*) AS candidates
        FROM journey j
        LEFT JOIN ranked r ON r.journey_id = j.id AND r.position = 1
        GROUP BY r.band
    """),
    ("vw_learning_effectiveness", """
        WITH item_hours AS (
            SELECT plan_id, SUM(hours) AS assigned_hours,
                   SUM(hours * progress_pct / 100.0) AS completed_hours
            FROM learning_plan_item
            GROUP BY plan_id
        ), plan_scores AS (
            SELECT p.id AS plan_id, p.journey_id, p.track, p.status,
                   p.target_hours, b.stage, b.cycle_no AS baseline_cycle,
                   b.avg_score AS before_score, n.cycle_no AS followup_cycle,
                   n.avg_score AS after_score,
                   COALESCE(h.assigned_hours, 0) AS assigned_hours,
                   COALESCE(h.completed_hours, 0) AS completed_hours
            FROM learning_plan p
            JOIN stage_attempt b ON b.id = p.stage_attempt_id
              AND b.journey_id = p.journey_id
              AND ((p.track = 'A' AND b.stage = 'JD') OR
                   (p.track = 'B' AND b.stage = 'INTERVIEW'))
            LEFT JOIN item_hours h ON h.plan_id = p.id
            LEFT JOIN stage_attempt n ON n.journey_id = b.journey_id
              AND n.stage = b.stage AND n.avg_score IS NOT NULL
              AND n.cycle_no = (
                  SELECT MIN(f.cycle_no) FROM stage_attempt f
                  WHERE f.journey_id = b.journey_id AND f.stage = b.stage
                    AND f.cycle_no > b.cycle_no AND f.avg_score IS NOT NULL
              )
        )
        SELECT plan_id, journey_id, track, status, target_hours, stage,
               baseline_cycle, followup_cycle, before_score, after_score,
               assigned_hours, completed_hours,
               after_score - before_score AS score_gain,
               1.0 * (after_score - before_score) /
                   NULLIF(completed_hours, 0) AS gain_per_hour
        FROM plan_scores
    """),
    ("vw_job_engagement", """
        SELECT p.source, d.channel, COUNT(DISTINCT m.id) AS matched_jobs,
               COUNT(d.id) AS deliveries,
               SUM(CASE WHEN d.sent_at IS NOT NULL THEN 1 ELSE 0 END) AS sent,
               SUM(CASE WHEN d.sent_at IS NOT NULL AND d.opened_at IS NOT NULL
                        THEN 1 ELSE 0 END) AS opened,
               SUM(CASE WHEN d.sent_at IS NOT NULL AND d.clicked_at IS NOT NULL
                        THEN 1 ELSE 0 END) AS clicked,
               SUM(CASE WHEN d.sent_at IS NOT NULL AND d.applied
                        THEN 1 ELSE 0 END) AS applied,
               COALESCE(1.0 * SUM(CASE WHEN d.sent_at IS NOT NULL
                                      AND d.clicked_at IS NOT NULL
                                      THEN 1 ELSE 0 END) /
                   NULLIF(SUM(CASE WHEN d.sent_at IS NOT NULL
                                   THEN 1 ELSE 0 END), 0), 0) AS ctr,
               COALESCE(1.0 * SUM(CASE WHEN d.sent_at IS NOT NULL AND d.applied
                                      THEN 1 ELSE 0 END) /
                   NULLIF(SUM(CASE WHEN d.sent_at IS NOT NULL
                                   THEN 1 ELSE 0 END), 0), 0) AS application_rate
        FROM job_match m
        JOIN job_posting p ON p.id = m.job_id
        LEFT JOIN job_delivery d ON d.match_id = m.id
        GROUP BY p.source, d.channel
    """),
)


def create_views(connection):
    """Create all six views; caller owns transaction and table creation.

    Deliberately not CREATE OR REPLACE / IF NOT EXISTS: migration mistakes should
    fail rather than silently retaining stale definitions.
    """
    for name, query in VIEW_DEFINITIONS:
        connection.execute(sa.text(f"CREATE VIEW {name} AS {query}"))


def drop_views(connection):
    """Drop views in reverse creation order, safe when some are already absent."""
    for name, _ in reversed(VIEW_DEFINITIONS):
        connection.execute(sa.text(f"DROP VIEW IF EXISTS {name}"))
