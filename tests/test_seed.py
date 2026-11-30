"""F2 fixture contracts against SQLite; production schema comes from migrations."""
from dataclasses import asdict
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import pytest
import sqlalchemy as sa

from backend import seed as fixtures
from backend.app.rules import RulesConfig, interview_gate, jd_gate, readiness
from db.schema_v1 import metadata


@pytest.fixture
def engine():
    engine = sa.create_engine("sqlite://")

    @sa.event.listens_for(engine, "connect")
    def foreign_keys(dbapi_connection, _):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    metadata.create_all(engine)
    yield engine
    engine.dispose()


def rows(connection, name):
    return connection.execute(sa.select(metadata.tables[name])).mappings().all()


def contents(connection):
    return {name: sorted((dict(row) for row in rows(connection, name)),
                         key=lambda row: str(row["id"]))
            for name in metadata.tables}


@pytest.fixture(scope="module")
def seeded():
    engine = sa.create_engine("sqlite://")

    @sa.event.listens_for(engine, "connect")
    def foreign_keys(dbapi_connection, _):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    metadata.create_all(engine)
    with engine.begin() as connection:
        fixtures.seed(connection)
    with engine.connect() as connection:
        yield connection
    engine.dispose()


def test_catalogue_counts_states_and_fictional_identity(seeded):
    expected = {"role": 5, "skill": 30, "role_skill": 30,
                "jd_assessment_def": 10, "learning_module": 60,
                "config_threshold": 1, "candidate": 200, "journey": 200,
                "psychometric_result": 180, "role_recommendation": 540}
    for name, count in expected.items():
        assert len(rows(seeded, name)) == count, name
    config = rows(seeded, "config_threshold")[0]
    assert config["role_id"] is None
    assert {name: config[name] for name in asdict(RulesConfig())} == {
        name: Decimal(str(value)) for name, value in asdict(RulesConfig()).items()
    }
    candidates = rows(seeded, "candidate")
    assert all(row["email"].endswith("@example.invalid") for row in candidates)
    assert len({row["id"] for row in candidates}) == 200
    assert {row["state"] for row in rows(seeded, "journey")} == set(fixtures._STATES)
    for role in rows(seeded, "role"):
        assert {row["seq"] for row in rows(seeded, "jd_assessment_def")
                if row["role_id"] == role["id"]} == {1, 2}
        modules = [row for row in rows(seeded, "learning_module") if row["role_id"] == role["id"]]
        assert len(modules) == 12
        assert {row["track"] for row in modules} == {"A", "B"}


def test_gating_learning_retries_and_readiness(seeded):
    data = {name: rows(seeded, name) for name in metadata.tables}
    question_sets = [row["question_set_id"] for row in data["assessment_attempt"]]
    scenarios = [row["scenario_id"] for row in data["interview_attempt"]]
    assert len(set(question_sets)) == len(question_sets)
    assert len(set(scenarios)) == len(scenarios)
    assert len(data["skill_score"]) == 6 * len(data["assessment_attempt"])
    assert len(data["interview_dimension_score"]) == 6 * len(data["interview_attempt"])
    for journey in data["journey"]:
        psych = next((row for row in data["psychometric_result"]
                      if row["candidate_id"] == journey["candidate_id"]), None)
        attempts = sorted((row for row in data["stage_attempt"] if row["journey_id"] == journey["id"]),
                          key=lambda row: row["started_at"])
        scores = {"JD": None, "INTERVIEW": None}
        snapshots = sorted((row for row in data["readiness_snapshot"]
                            if row["journey_id"] == journey["id"]), key=lambda row: row["created_at"])
        assert snapshots[0]["ri"] == 0
        for stage in attempts:
            assert psych is not None
            assert psych["taken_at"] < stage["started_at"]
            assert journey["target_role_id"] is not None
            cfg = RulesConfig(**stage["config_used"])
            if stage["stage"] == "JD":
                components = [row["score"] for row in data["assessment_attempt"]
                              if row["stage_attempt_id"] == stage["id"]]
                gate = jd_gate(*components, cfg)
            else:
                assert any(row["stage"] == "JD" and row["decision"] == "INTERVIEW"
                           and row["closed_at"] < stage["started_at"] for row in attempts)
                components = [row["overall_score"] for row in data["interview_attempt"]
                              if row["stage_attempt_id"] == stage["id"]]
                gate = interview_gate(*components, cfg)
            assert stage["avg_score"] == Decimal(str(gate["avg"]))
            assert stage["decision"] == gate["decision"]
            assert stage["threshold_used"] == Decimal(str(gate["threshold"]))
            scores[stage["stage"]] = stage["avg_score"]
            snapshot = next(row for row in snapshots if row["created_at"] == stage["closed_at"])
            expected = readiness(psych["fit_score"], scores["JD"], scores["INTERVIEW"], cfg,
                                 role_fit=stage["decision"] == "ROLE_FIT")
            for key, value in expected.items():
                if key != "provisional":
                    assert snapshot[key] == (Decimal(str(value)) if isinstance(value, float) else value)
            plans = [row for row in data["learning_plan"] if row["stage_attempt_id"] == stage["id"]]
            assert bool(plans) == ("hours" in gate)
            if plans:
                plan = plans[0]
                assert plan["target_hours"] == Decimal(str(gate["hours"]))
                assert plan["track"] == ("A" if stage["stage"] == "JD" else "B")
                items = [row for row in data["learning_plan_item"] if row["plan_id"] == plan["id"]]
                assert sum(row["hours"] for row in items) == plan["target_hours"]
                if plan["status"] == "COMPLETED":
                    assert plan["quiz_passed"]
                    assert all(row["progress_pct"] >= cfg.completion_pct for row in items)
                    retry = next(row for row in attempts if row["stage"] == stage["stage"]
                                 and row["cycle_no"] == stage["cycle_no"] + 1)
                    assert retry["started_at"] >= plan["next_eligible_at"]
                    assert retry["started_at"] >= plan["completed_at"]
                    assert retry["started_at"] >= stage["closed_at"] + timedelta(days=cfg.cooloff_days)
        assert journey["ri_latest"] == snapshots[-1]["ri"]
        assert (snapshots[-1]["band"] == "Job Ready") == (journey["state"] == "ROLE_FIT")
        assert journey["current_cycle"] == max([row["cycle_no"] for row in attempts] or [1])
        if journey["state"] in {"REGISTERED", "PSYCHOMETRIC_DONE", "ROLE_SELECTED", "JD_ASSESSMENT"}:
            assert not attempts
        if journey["state"] == "REGISTERED":
            assert psych is None
        if journey["state"] == "LEARNING_A":
            assert attempts[-1]["decision"] == "LEARNING_A"
        if journey["state"] == "LEARNING_B":
            assert attempts[-1]["decision"] == "LEARNING_B"
        if journey["state"] == "ROLE_FIT":
            assert attempts[-1]["decision"] == "ROLE_FIT"


def test_idempotence_and_no_overwrite(engine):
    with engine.begin() as connection:
        fixtures.seed(connection)
        candidate = metadata.tables["candidate"]
        connection.execute(candidate.update().where(candidate.c.email == "candidate-000@example.invalid")
                           .values(name="Existing edited record"))
        before = contents(connection)
        fixtures.seed(connection)
        assert contents(connection) == before


def test_reuses_existing_catalogue_config_and_skips_email_collision(engine):
    with engine.begin() as connection:
        institution_id, batch_id, role_id, candidate_id = (uuid4() for _ in range(4))
        connection.execute(metadata.tables["institution"].insert().values(
            id=institution_id, name="Fictional Example Institute"))
        connection.execute(metadata.tables["batch"].insert().values(
            id=batch_id, institution_id=institution_id, name="Synthetic Cohort 1", branch="Existing"))
        connection.execute(metadata.tables["role"].insert().values(
            id=role_id, name="Software Engineer", family="Existing"))
        connection.execute(metadata.tables["candidate"].insert().values(
            id=candidate_id, batch_id=batch_id, name="Existing record", email="candidate-000@example.invalid"))
        connection.execute(metadata.tables["config_threshold"].insert().values(
            role_id=None, jd_pass=95, int_pass=90, max_cycles=1))
        connection.execute(metadata.tables["config_threshold"].insert().values(
            role_id=role_id, jd_pass=98, int_pass=95))
        before = {name: [dict(row) for row in rows(connection, name)]
                  for name in ("institution", "batch", "role", "candidate", "config_threshold")}
        fixtures.seed(connection)
        for name, originals in before.items():
            after = {row["id"]: dict(row) for row in rows(connection, name)}
            assert all(after[row["id"]] == row for row in originals)
        assert len(rows(connection, "candidate")) == 200
        assert not any(row["candidate_id"] == candidate_id for row in rows(connection, "journey"))
        assert len(rows(connection, "config_threshold")) == 2
        for stage in rows(connection, "stage_attempt"):
            journey = next(row for row in rows(connection, "journey") if row["id"] == stage["journey_id"])
            expected = (98 if stage["stage"] == "JD" else 95) if journey["target_role_id"] == role_id else (95 if stage["stage"] == "JD" else 90)
            assert stage["threshold_used"] == expected
            if journey["target_role_id"] != role_id:
                assert stage["cycle_no"] == 1


def test_caller_rollback_and_active_transaction_required(engine):
    with engine.connect() as connection:
        with pytest.raises(ValueError, match="active caller transaction"):
            fixtures.seed(connection)
        transaction = connection.begin()
        fixtures.seed(connection)
        transaction.rollback()
        assert all(not rows(connection, name) for name in metadata.tables)


def test_error_rolls_back_seed_but_not_caller_work(engine):
    with engine.begin() as connection:
        connection.execute(metadata.tables["role"].insert().values(name="Caller-owned role"))
        before = contents(connection)
        original = fixtures._candidate

        def fail_after_one(connection, index, catalogue, batches):
            if index == 1:
                raise RuntimeError("injected failure")
            original(connection, index, catalogue, batches)

        with patch.object(fixtures, "_candidate", side_effect=fail_after_one):
            with pytest.raises(RuntimeError, match="injected failure"):
                fixtures.seed(connection)
        assert contents(connection) == before


def test_missing_schema_is_not_created():
    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            with pytest.raises(sa.exc.SQLAlchemyError):
                fixtures.seed(connection)
            assert sa.inspect(connection).get_table_names() == []
    finally:
        engine.dispose()


def test_cli_requires_url_and_uses_engine_transaction(engine, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(SystemExit, match="DATABASE_URL is required"):
        fixtures.main()
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    with patch.object(fixtures.sa, "create_engine", return_value=engine) as create, \
            patch.object(engine, "dispose") as dispose:
        fixtures.main()
        create.assert_called_once_with("sqlite://")
        dispose.assert_called_once()
        with engine.connect() as connection:
            assert len(rows(connection, "candidate")) == 200
