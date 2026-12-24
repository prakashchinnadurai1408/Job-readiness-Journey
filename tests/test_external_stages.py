"""EXTERNAL_STAGES: an outside engine (PluginLive) runs the JD tests and AI interviews."""
import json
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from backend.journey.external import external_stages
from db import schema_v1 as t
from tests.test_automation import signed
from tests.test_journey_delivery import assessment, drain, platform, provision  # noqa: F401


def test_unknown_stage_is_rejected(monkeypatch):
    monkeypatch.setenv("EXTERNAL_STAGES", "jd, quiz")
    with pytest.raises(ValueError):
        external_stages()


def callback(client, kind, event, journey_id, data):
    path = f"/integrations/{kind}"
    body = json.dumps(dict(event=event, journey_id=str(journey_id), data=data)).encode()
    response = client.post(path, content=body, headers=signed(body, path))
    assert response.status_code in (200, 202), response.text


def test_external_jd_and_interviews_drive_the_journey(platform, monkeypatch):
    monkeypatch.setenv("EXTERNAL_STAGES", "jd,interview")
    client, factory, provider = platform
    candidate, role, definitions, auth, _ = provision(client, factory)
    assessment(client, auth, dict(kind="PSYCHOMETRIC"))
    drain(factory, provider)
    client.post("/candidate/journey/role", json=dict(role_id=role["id"]), headers=auth)
    drain(factory, provider)

    dashboard = client.get("/candidate/journey", headers=auth).json()
    assert dashboard["external_stages"] == ["interview", "jd"]
    assert dashboard["journey"]["state"] == "JD_ASSESSMENT"
    refused = client.post(
        "/candidate/journey/assessments",
        json=dict(kind="JD", definition_id=definitions[0]["id"]),
        headers=auth,
    )
    assert refused.status_code == 409

    with factory() as db:
        journey = db.scalar(
            sa.select(t.journey.c.id).where(t.journey.c.candidate_id == UUID(candidate["id"]))
        )
        attempt = db.scalar(
            sa.select(t.stage_attempt.c.id).where(
                t.stage_attempt.c.journey_id == journey, t.stage_attempt.c.stage == "JD"
            )
        )
        skill = db.scalar(sa.select(t.skill.c.id))
    # PluginLive floats ONE role-based test per JD attempt: its score alone decides the gate.
    callback(client, "jd-assessment", "jd.scored", journey, dict(
        stage_attempt_id=str(attempt), seq=1, score=95,
        jd_def_id=next(d["id"] for d in definitions if d["seq"] == 1), question_set_id=str(uuid4()),
        skill_scores=[dict(skill_id=str(skill), score=95, max_score=100)],
    ))
    drain(factory, provider)

    assert client.get("/candidate/journey", headers=auth).json()["journey"]["state"] == "AI_INTERVIEW"
    assert client.get("/candidate/journey/interviews", headers=auth).json() == []
    refused = client.post("/candidate/journey/interviews", json=dict(
        stage_attempt_id=str(attempt), seq=1, answers=["x"] * 8, consent=True), headers=auth)
    assert refused.status_code == 409

    # The adapter learns what to assign (and the scenario ids to report) from the poll.
    path = "/integrations/assignments/poll"
    body = json.dumps(dict(event="assignments.requested", journey_id=None, data={})).encode()
    items = client.post(path, content=body, headers=signed(body, path)).json()["items"]
    mine = next(i for i in items if i["journey_id"] == str(journey))
    assert mine["state"] == "AI_INTERVIEW"
    # ONE AI interview per attempt: its score alone decides the interview gate.
    scenarios = {s["seq"]: s["scenario_id"] for s in mine["interviews"]}
    assert list(scenarios) == [1]
    interview = mine["stage_attempt"]["id"]
    dimensions = {d: dict(score=90, evidence="engine evidence")
                  for d in ("knowledge", "problem_solving", "communication", "STAR", "presence")}
    callback(client, "interview", "interview.scored", journey, dict(
        stage_attempt_id=str(interview), seq=1, score=90,
        scenario_id=scenarios[1], dimensions=dimensions,
        rubric_version="ai-interview-v2", model_version="pluginlive",
    ))
    drain(factory, provider)
    state = client.get("/candidate/journey", headers=auth).json()["journey"]["state"]
    assert state in ("ROLE_FIT", "JOB_MATCHING")


def test_readiness_poll_is_signed_paged_and_pii_free(platform):
    client, factory, provider = platform
    candidate, role, definitions, auth, _ = provision(client, factory)
    path = "/integrations/readiness/poll"
    body = json.dumps(dict(event="readiness.requested", journey_id=None, data=dict(limit=1))).encode()
    assert client.post(path, content=body, headers={}).status_code == 401
    result = client.post(path, content=body, headers=signed(body, path)).json()
    assert len(result["items"]) == 1
    item = result["items"][0]
    assert item["candidate_id"] == candidate["id"] and item["job_ready"] is False
    assert "email" not in json.dumps(result)
