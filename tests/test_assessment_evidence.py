"""Canonical evidence validation and deterministic learning allocation contracts."""
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from db import schema_v1 as schema
from tests.test_automation import (
    endpoint, candidate, catalogue, assigned_jd, contents, invoke, submit_scores,
)


def role_skill(factory, candidate):
    with factory() as db:
        return db.scalar(sa.select(schema.role_skill.c.skill_id).where(
            schema.role_skill.c.role_id == candidate["role"]))


@pytest.mark.parametrize("kind", ["null", "empty", "duplicate", "foreign", "range", "bool"])
def test_invalid_skill_evidence_is_atomic(endpoint, candidate, catalogue, kind):
    client, factory = endpoint
    stage_id = assigned_jd(client, candidate)
    entry = {"skill_id": str(role_skill(factory, candidate)), "score": 20, "max_score": 50}
    entries = [entry]
    if kind == "null":
        entries = None
    elif kind == "empty":
        entries = []
    elif kind == "duplicate":
        entries.append(dict(entry))
    elif kind == "foreign":
        entry["skill_id"] = str(uuid4())
    elif kind == "range":
        entry["score"] = 51
    else:
        entry["score"] = True
    before = contents(factory)
    response = invoke(client, "WF-04", "jd.scored", candidate["journey"], {
        "stage_attempt_id": stage_id, "seq": 1, "score": 60,
        "jd_def_id": str(catalogue[0]), "skill_scores": entries})
    assert response.status_code == 422, response.text
    assert contents(factory) == before


@pytest.mark.parametrize("track", ["A", "B"])
def test_evidence_prioritizes_weakest_skill_with_exact_hours(endpoint, candidate, catalogue, track):
    client, factory = endpoint
    strong = role_skill(factory, candidate)
    weak = uuid4()
    # Intentionally give the weak skill the last module UUID: ranking must use evidence.
    weak_module = UUID(int=(1 << 128) - 1)
    with factory.begin() as db:
        db.execute(schema.skill.insert().values(id=weak, name="Synthetic weak skill"))
        db.execute(schema.role_skill.insert().values(role_id=candidate["role"], skill_id=weak))
        db.execute(schema.learning_module.insert().values(
            id=weak_module, title="Targeted learning", role_id=candidate["role"],
            skill_id=weak, track="BOTH", hours=10))
    stage_id = assigned_jd(client, candidate)
    for seq in (1, 2):
        response = invoke(client, "WF-04", "jd.scored", candidate["journey"], {
            "stage_attempt_id": stage_id, "seq": seq, "score": 60 if track == "A" else 90,
            "jd_def_id": str(catalogue[seq - 1]), "skill_scores": [
                {"skill_id": str(strong), "score": 40, "max_score": 50},
                {"skill_id": str(weak), "score": 30, "max_score": 100}]})
        assert response.status_code == 200, response.text
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(schema.skill_score)) == 4
    if track == "B":
        response = invoke(client, "WF-06", "interview.assign", candidate["journey"], {})
        assert response.status_code == 200, response.text
        stage_id = response.json()["stage_attempt_id"]
        submit_scores(client, candidate, catalogue, stage_id, "INTERVIEW", 60)
    workflow = "WF-05" if track == "A" else "WF-08"
    response = invoke(client, workflow, "learning.assign", candidate["journey"], {})
    assert response.status_code == 200, response.text
    plan_id = response.json()["plan_id"]
    with factory() as db:
        items = db.execute(sa.select(schema.learning_plan_item).where(
            schema.learning_plan_item.c.plan_id == UUID(plan_id)).order_by(
                schema.learning_plan_item.c.seq)).mappings().all()
        assert items[0]["module_id"] == weak_module
        assert items[0]["hours"] == Decimal(10)
        assert sum(item["hours"] for item in items) == Decimal(str(response.json()["target_hours"]))
    before = contents(factory)
    replay = invoke(client, workflow, "learning.assign", candidate["journey"], {})
    assert replay.json()["plan_id"] == plan_id
    after = contents(factory)
    assert after["learning_plan_item"] == before["learning_plan_item"]


def rubric():
    return {"dimensions": {name: {"score": 60, "evidence": "Synthetic assessment observation"}
                           for name in ("knowledge", "problem_solving", "communication", "STAR", "presence")},
            "rubric_version": "rubric-v1", "model_version": "synthetic-v1"}


@pytest.mark.parametrize("kind", ["valid", "missing-version", "missing-dimension", "empty-evidence", "weighted"])
def test_interview_rubric_contract(endpoint, candidate, catalogue, kind):
    client, factory = endpoint
    stage_id = assigned_jd(client, candidate)
    submit_scores(client, candidate, catalogue, stage_id, "JD", 90)
    response = invoke(client, "WF-06", "interview.assign", candidate["journey"], {})
    data = {"stage_attempt_id": response.json()["stage_attempt_id"], "seq": 1,
            "scenario_id": response.json()["interviews"][0]["scenario_id"], "score": 60, **rubric()}
    if kind == "missing-version":
        del data["rubric_version"]
    elif kind == "missing-dimension":
        del data["dimensions"]["STAR"]
    elif kind == "empty-evidence":
        data["dimensions"]["STAR"]["evidence"] = " "
    elif kind == "weighted":
        data["score"] = 61
    before = contents(factory)
    response = invoke(client, "WF-07", "interview.scored", candidate["journey"], data)
    assert response.status_code == (200 if kind == "valid" else 422), response.text
    if kind != "valid":
        assert contents(factory) == before
    else:
        with factory() as db:
            row = db.execute(sa.select(schema.interview_attempt)).mappings().one()
            assert row["rubric_version"] == "rubric-v1"
            assert row["model_version"] == "synthetic-v1"
            dimensions = db.execute(sa.select(schema.interview_dimension_score)).mappings().all()
            assert len(dimensions) == 5
            assert {d["dimension"] for d in dimensions} == set(data["dimensions"])
            assert all(d["score"] == 60 and d["evidence"] for d in dimensions)
