"""SQLite data contracts and Alembic offline DDL for the frozen F2 views."""
from datetime import datetime, timedelta, timezone
from io import StringIO
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from db import schema_v1 as schema
from db.views_v1 import VIEW_DEFINITIONS, create_views, drop_views


NOW = datetime(2026, 11, 30, tzinfo=timezone.utc)
NAMES = {
    "vw_funnel_stage", "vw_score_trend", "vw_skill_gap",
    "vw_readiness_cohort", "vw_learning_effectiveness", "vw_job_engagement",
}


class Data:
    def __init__(self, connection):
        self.connection = connection
        institution = self.add("institution", name="Synthetic institution")
        self.batch = self.add("batch", institution_id=institution, name="Test batch")
        self.role = self.add("role", name="Analyst")
        self.defs = [self.add("jd_assessment_def", role_id=self.role, seq=seq,
                              title=f"Assessment {seq}", question_bank_id=f"bank-{seq}")
                     for seq in (1, 2)]

    def add(self, table_name, **values):
        values.setdefault("id", uuid4())
        self.connection.execute(schema.metadata.tables[table_name].insert().values(**values))
        return values["id"]

    def journey(self, **values):
        candidate = self.add("candidate", batch_id=self.batch, name="Synthetic candidate")
        values.setdefault("target_role_id", self.role)
        return self.add("journey", candidate_id=candidate, **values)

    def stage(self, journey, cycle=1, stage="JD", score=None, **values):
        return self.add("stage_attempt", journey_id=journey, cycle_no=cycle,
                        stage=stage, avg_score=score, **values)

    def assessment(self, stage, seq=1, submitted=True):
        return self.add("assessment_attempt", stage_attempt_id=stage,
                        jd_def_id=self.defs[seq - 1], score=50, question_set_id=str(uuid4()),
                        submitted_at=NOW if submitted else None)

    def skill_score(self, assessment, skill, score, maximum=100):
        return self.add("skill_score", assessment_attempt_id=assessment,
                        skill_id=skill, score=score, max_score=maximum)

    def plan(self, journey, stage, track="A"):
        return self.add("learning_plan", journey_id=journey, stage_attempt_id=stage,
                        track=track, target_hours=30, status="ACTIVE")

    def rows(self, view):
        assert view in NAMES
        return self.connection.execute(sa.text(f"SELECT * FROM {view}")).mappings().all()


@pytest.fixture
def data():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("PRAGMA foreign_keys = ON"))
        schema.metadata.create_all(connection)
        create_views(connection)
        yield Data(connection)
    engine.dispose()


def test_empty_views_and_drop_recreate(data):
    assert set(sa.inspect(data.connection).get_view_names()) == NAMES
    for name in NAMES:
        assert data.rows(name) == []
    drop_views(data.connection)
    drop_views(data.connection)
    assert sa.inspect(data.connection).get_view_names() == []
    create_views(data.connection)
    assert set(sa.inspect(data.connection).get_view_names()) == NAMES


@pytest.mark.parametrize("dialect", ["sqlite", "postgresql"])
def test_alembic_offline_sql(dialect):
    output = StringIO()
    context = MigrationContext.configure(
        dialect_name=dialect, opts={"as_sql": True, "output_buffer": output}
    )
    connection = Operations(context).get_bind()
    create_views(connection)
    drop_views(connection)
    sql = output.getvalue()
    assert sql.count("CREATE VIEW ") == 6
    assert sql.count("DROP VIEW IF EXISTS ") == 6
    assert [sql.index(f"CREATE VIEW {name} AS") for name, _ in VIEW_DEFINITIONS] == sorted(
        sql.index(f"CREATE VIEW {name} AS") for name, _ in VIEW_DEFINITIONS
    )
    drops = [sql.index(f"DROP VIEW IF EXISTS {name}")
             for name, _ in reversed(VIEW_DEFINITIONS)]
    assert drops == sorted(drops)
    assert "DISTINCT ON" not in sql
    assert "LATERAL" not in sql


def test_funnel_is_current_state_and_trend_keeps_stage_cycles(data):
    journey = data.journey(state="LEARNING_A")
    data.journey(state="REGISTERED")
    data.journey(state="REGISTERED", target_role_id=None)
    data.stage(journey, score=40, decision="LEARNING_A", closed_at=NOW)
    data.stage(journey, cycle=2, score=90, decision="INTERVIEW", closed_at=NOW)
    data.stage(journey, stage="INTERVIEW", score=70, decision="LEARNING_B")
    data.stage(journey, cycle=2, stage="INTERVIEW")
    assert {row["state"]: row["candidates"] for row in data.rows("vw_funnel_stage")} == {
        "REGISTERED": 2, "LEARNING_A": 1,
    }
    rows = data.rows("vw_score_trend")
    assert len(rows) == 4
    assert {(row["stage"], row["cycle_no"]): row["avg_score"] for row in rows} == {
        ("JD", 1): 40, ("JD", 2): 90, ("INTERVIEW", 1): 70,
        ("INTERVIEW", 2): None,
    }
    assert next(row for row in rows if row["avg_score"] == 90)["decision"] == "INTERVIEW"


def test_skill_gap_latest_jd_equal_candidate_weight_and_missing_skills(data):
    sql = data.add("skill", name="SQL")
    unseen = data.add("skill", name="Unobserved")
    extra = data.add("skill", name="Unmapped")
    for skill in (sql, unseen):
        data.add("role_skill", role_id=data.role, skill_id=skill)
    first = data.journey()
    old = data.stage(first, score=0)
    data.skill_score(data.assessment(old), sql, 0)
    latest = data.stage(first, cycle=2, score=75)
    a1 = data.assessment(latest)
    a2 = data.assessment(latest, seq=2)
    data.skill_score(a1, sql, 1, maximum=2)
    data.skill_score(a2, sql, 100)
    data.skill_score(a1, extra, 20, maximum=40)
    # An interview cycle with a higher number must not displace the latest JD.
    interview = data.stage(first, cycle=9, stage="INTERVIEW", score=0)
    data.skill_score(data.assessment(interview), sql, 0)
    second = data.journey()
    data.skill_score(data.assessment(data.stage(second, score=25)), sql, 1, maximum=4)
    # An unfinished latest cycle must not resurrect old scores.
    third = data.journey()
    data.skill_score(data.assessment(data.stage(third, score=100)), sql, 100)
    pending = data.stage(third, cycle=2)
    data.skill_score(data.assessment(pending, submitted=False), sql, 100)
    data.journey()  # Missing scores do not become zeros.
    rows = {row["skill"]: row for row in data.rows("vw_skill_gap")}
    assert rows["SQL"]["avg_pct"] == 50  # mean(mean(50,100),25), not mean(50,100,25)
    assert rows["SQL"]["candidates"] == 2
    assert rows["Unmapped"]["avg_pct"] == 50
    assert rows["Unobserved"]["avg_pct"] is None
    assert rows["Unobserved"]["candidates"] == 0


def test_skill_gap_null_role_and_zero_scores(data):
    skill = data.add("skill", name="Numeracy")
    journey = data.journey(target_role_id=None)
    data.skill_score(data.assessment(data.stage(journey)), skill, 0)
    row, = data.rows("vw_skill_gap")
    assert row["role_id"] is None
    assert row["avg_pct"] == 0
    assert row["candidates"] == 1


def test_readiness_latest_snapshot_ties_and_unknown_band(data):
    first = data.journey(ri_latest=99)
    second = data.journey()
    data.journey(ri_latest=80)  # No snapshot: NULL band, not inferred from cache.

    def snapshot(journey, band, created_at, **values):
        return data.add("readiness_snapshot", journey_id=journey, ri=60, band=band,
                        gap_points=30, gap_hours=45, created_at=created_at, **values)

    snapshot(first, "Foundation", NOW - timedelta(days=1))
    snapshot(first, "Developing", NOW, id=UUID(int=1))
    snapshot(first, "Almost Ready", NOW, id=UUID(int=2))
    snapshot(second, "Foundation", NOW - timedelta(days=2))
    snapshot(second, "Job Ready", NOW)
    counts = {row["band"]: row["candidates"] for row in data.rows("vw_readiness_cohort")}
    assert counts == {"Almost Ready": 1, "Job Ready": 1, None: 1}
    assert sum(counts.values()) == 3


def test_learning_effectiveness_same_stage_first_scored_followup_and_hours(data):
    journey = data.journey()
    base = data.stage(journey, score=40)
    data.stage(journey, cycle=2)  # Unscored retry is skipped.
    data.stage(journey, cycle=3, score=70)
    data.stage(journey, cycle=4, score=99)  # Not the first scored follow-up.
    interview = data.stage(journey, stage="INTERVIEW", score=80)
    data.stage(journey, stage="INTERVIEW", cycle=2, score=90)
    plan = data.plan(journey, base)
    interview_plan = data.plan(journey, interview, track="B")
    skill = data.add("skill", name="Analysis")
    module = data.add("learning_module", title="Practice", skill_id=skill,
                      role_id=data.role, hours=10, track="BOTH")
    for seq, hours, progress in ((1, 10, 50), (2, 20, 100)):
        data.add("learning_plan_item", plan_id=plan, module_id=module,
                 seq=seq, hours=hours, progress_pct=progress)
    rows = {row["track"]: row for row in data.rows("vw_learning_effectiveness")}
    assert len(rows) == 2
    a = rows["A"]
    assert a["baseline_cycle"] == 1
    assert a["followup_cycle"] == 3
    assert a["before_score"] == 40
    assert a["after_score"] == 70
    assert a["score_gain"] == 30
    assert a["assigned_hours"] == 30
    assert a["completed_hours"] == 25
    assert a["gain_per_hour"] == pytest.approx(1.2)
    b = rows["B"]
    assert b["plan_id"] == interview_plan.hex
    assert b["score_gain"] == 10
    assert b["completed_hours"] == 0
    assert b["gain_per_hour"] is None


def test_learning_missing_scores_zero_progress_and_negative_gain(data):
    journey = data.journey()
    missing = data.stage(journey)
    missing_plan = data.plan(journey, missing)
    scored = data.stage(journey, cycle=2, score=80)
    zero_plan = data.plan(journey, scored)
    last = data.stage(journey, cycle=3, score=60)
    pending_plan = data.plan(journey, last)
    skill = data.add("skill", name="Practice")
    module = data.add("learning_module", title="Practice", skill_id=skill,
                      role_id=data.role, hours=10, track="A")
    data.add("learning_plan_item", plan_id=zero_plan, module_id=module,
             seq=1, hours=10, progress_pct=0)
    rows = {row["plan_id"]: row for row in data.rows("vw_learning_effectiveness")}
    assert rows[missing_plan.hex]["before_score"] is None
    assert rows[missing_plan.hex]["score_gain"] is None
    assert rows[zero_plan.hex]["score_gain"] == -20
    assert rows[zero_plan.hex]["gain_per_hour"] is None
    assert rows[pending_plan.hex]["after_score"] is None
    assert rows[pending_plan.hex]["score_gain"] is None


def test_learning_excludes_cross_journey_or_track_mismatches(data):
    first, second = data.journey(), data.journey()
    data.plan(second, data.stage(first, score=50))
    data.plan(first, data.stage(first, stage="INTERVIEW", score=50), track="A")
    assert data.rows("vw_learning_effectiveness") == []


def test_job_engagement_delivery_grain_channels_and_zero_denominators(data):
    journey = data.journey()
    candidate = data.connection.execute(
        sa.select(schema.journey.c.candidate_id).where(schema.journey.c.id == journey)
    ).scalar_one()

    def match(source):
        job = data.add("job_posting", source=source, external_id=str(uuid4()),
                       title="Analyst", company="Synthetic company", url="https://example.test/job")
        return data.add("job_match", candidate_id=candidate, job_id=job, score=90)

    first = match("Portal")
    second = match("Portal")
    match("Empty")  # A match with no delivery is retained.
    data.add("job_delivery", match_id=first, channel="email", sent_at=NOW,
             opened_at=NOW, clicked_at=NOW, applied=True)
    data.add("job_delivery", match_id=first, channel="email", sent_at=NOW)
    data.add("job_delivery", match_id=first, channel="chat", sent_at=NOW, clicked_at=NOW)
    # Inconsistent unsent engagement must not inflate the rates.
    data.add("job_delivery", match_id=second, channel="email", opened_at=NOW,
             clicked_at=NOW, applied=True)
    data.add("job_delivery", match_id=second, channel="pending")
    rows = {(row["source"], row["channel"]): row for row in data.rows("vw_job_engagement")}
    email = rows[("Portal", "email")]
    assert {key: email[key] for key in
            ("matched_jobs", "deliveries", "sent", "opened", "clicked", "applied")} == {
        "matched_jobs": 2, "deliveries": 3, "sent": 2, "opened": 1, "clicked": 1, "applied": 1,
    }
    assert email["ctr"] == pytest.approx(.5)
    assert email["application_rate"] == pytest.approx(.5)
    assert rows[("Portal", "chat")]["ctr"] == 1
    for key in (("Empty", None), ("Portal", "pending")):
        assert rows[key]["sent"] == 0
        assert rows[key]["ctr"] == 0
        assert rows[key]["application_rate"] == 0
    assert rows[("Empty", None)]["matched_jobs"] == 1
    assert rows[("Empty", None)]["deliveries"] == 0
