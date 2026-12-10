"""Phase 2 audited generation and canonical assignment contracts."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from db import schema_v1 as schema
from db.schema_v4 import interview_assignment, recommendation_detail
from tests.test_automation import (
    endpoint, candidate, catalogue, assigned_jd, contents, invoke, submit_scores,
)


def psychometric(client, candidate, **kwargs):
    return invoke(client, "WF-02", "psychometric.submitted", candidate["journey"], {
        "traits": {"analysis": 90}, "aptitude": {"logic": 80},
        "interests": {"technology": 95}, "fit_score": 90}, **kwargs)


def test_recommendations_audited_selected_and_replayed(endpoint, candidate, catalogue):
    client, factory = endpoint
    request_id = str(uuid4())
    response = psychometric(client, candidate, request_id=request_id)
    assert response.status_code == 200, response.text
    result = response.json()
    assert len(result["role_recommendations"]) == 3
    assert len(client.ai_client.calls) == 1
    replay = psychometric(client, candidate, request_id=request_id)
    assert replay.json() == result
    assert len(client.ai_client.calls) == 1
    with factory() as db:
        rows = db.execute(sa.select(schema.role_recommendation).order_by(
            schema.role_recommendation.c.rank)).mappings().all()
        assert [row["rank"] for row in rows] == [1, 2, 3]
        details = db.execute(sa.select(recommendation_detail)).mappings().all()
        assert len(details) == 3
        assert {str(row["run_id"]) for row in details} == {result["run_id"]}
        assert all(row["strengths"] and row["watchouts"] for row in details)
        run = db.execute(sa.select(schema.ai_run).where(
            schema.ai_run.c.id == UUID(result["run_id"]))).mappings().one()
        assert (run["prompt_id"], run["workflow"]) == ("P1", "WF-02")
    response = invoke(client, "WF-03", "role.selected", candidate["journey"],
                      {"role_id": str(candidate["role"])})
    assert response.status_code == 200, response.text
    with factory() as db:
        selected = db.execute(sa.select(schema.role_recommendation.c.role_id).where(
            schema.role_recommendation.c.selected.is_(True))).scalars().all()
        assert selected == [candidate["role"]]


def test_nonrecommended_role_rejected(endpoint, candidate, catalogue):
    client, factory = endpoint
    assert psychometric(client, candidate).status_code == 200
    other = uuid4()
    with factory.begin() as db:
        db.execute(schema.role.insert().values(id=other, name="Unrecommended"))
    before = contents(factory)
    response = invoke(client, "WF-03", "role.selected", candidate["journey"],
                      {"role_id": str(other)})
    assert response.status_code == 422
    assert contents(factory) == before


@pytest.mark.parametrize("threshold", [90, 95])
def test_interview_gate_and_audited_scripts(endpoint, candidate, catalogue, threshold):
    client, factory = endpoint
    with factory.begin() as db:
        db.execute(schema.config_threshold.update().values(jd_pass=threshold))
    stage = assigned_jd(client, candidate)
    before = contents(factory)
    assert invoke(client, "WF-06", "interview.assign", candidate["journey"], {}).status_code == 409
    assert contents(factory) == before
    submit_scores(client, candidate, catalogue, stage, "JD", threshold)
    request_id = str(uuid4())
    response = invoke(client, "WF-06", "interview.assign", candidate["journey"], {},
                      request_id=request_id)
    assert response.status_code == 200, response.text
    result = response.json()
    assert len(result["interviews"]) == 2
    calls = [data for prompt, data in client.ai_client.calls if prompt == "P3"]
    assert len(calls) == 2
    assert calls[0]["skills"] == ["Synthetic SQL"]
    assert "Synthetic JD 1" in calls[0]["role"]
    assert "Synthetic JD 2" in calls[1]["role"]
    first = result["interviews"][0]["script"]["questions"]
    assert calls[1]["previous_questions"] == [q["question"] for q in first]
    with factory() as db:
        rows = db.execute(sa.select(interview_assignment)).mappings().all()
        assert len(rows) == 2
        assert {str(row["run_id"]) for row in rows} == {
            entry["run_id"] for entry in result["interviews"]}
    replay = invoke(client, "WF-06", "interview.assign", candidate["journey"], {},
                    request_id=request_id)
    assert replay.json() == result
    assert len(client.ai_client.calls) == 3
    before = contents(factory)
    bad = invoke(client, "WF-07", "interview.scored", candidate["journey"], {
        "stage_attempt_id": result["stage_attempt_id"], "seq": 1,
        "scenario_id": "unassigned", "score": 90})
    assert bad.status_code == 422
    assert contents(factory) == before


def test_provider_failure_is_durable_without_business_effects(endpoint, candidate, monkeypatch):
    from backend.ai.client import ProviderError

    client, factory = endpoint
    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        raise ProviderError("synthetic failure")

    monkeypatch.setattr(client.ai_client, "complete", fail)
    before = contents(factory)
    response = psychometric(client, candidate)
    assert response.status_code == 502
    assert response.json()["detail"]["route"] == "WF-14"
    after = contents(factory)
    assert len(after.pop("ai_run")) == 1
    before.pop("ai_run")
    assert after == before
    assert psychometric(client, candidate).status_code == 502
    assert len(calls) == 1


@pytest.mark.parametrize("changed", [False, True], ids=["identical", "conflicting"])
def test_signed_request_claim_precedes_billable_generation(
        endpoint, candidate, monkeypatch, changed):
    from db.schema_v2 import ai_request
    from uuid import NAMESPACE_URL, uuid5

    client, factory = endpoint
    started, release = Event(), Event()
    complete = client.ai_client.complete
    calls = []

    def blocking(*args, **kwargs):
        calls.append(1)
        started.set()
        assert release.wait(10), "test did not release provider"
        return complete(*args, **kwargs)

    monkeypatch.setattr(client.ai_client, "complete", blocking)
    request_id = str(uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(psychometric, client, candidate, request_id=request_id)
        try:
            assert started.wait(10), "provider did not start"
            with factory() as db:
                receipt = db.execute(sa.select(ai_request).where(
                    ai_request.c.request_id == str(uuid5(
                        NAMESPACE_URL, f"automation-request:{request_id}"))
                )).mappings().one()
                assert receipt["status_code"] is None
                assert len(receipt["request_hash"]) == 64
            if changed:
                duplicate = pool.submit(
                    invoke, client, "WF-02", "psychometric.submitted", candidate["journey"],
                    {"traits": {"analysis": 50}, "aptitude": {"logic": 80},
                     "interests": {"technology": 95}, "fit_score": 90},
                    request_id=request_id).result(10)
            else:
                duplicate = pool.submit(
                    psychometric, client, candidate, request_id=request_id).result(10)
            assert duplicate.status_code == 409
            if changed:
                assert duplicate.json()["detail"] == "Request ID already used for different content"
            else:
                assert duplicate.headers["retry-after"] == "2"
            assert len(calls) == 1
        finally:
            release.set()
        result = first.result(10)
    assert result.status_code == 200, result.text
    replay = psychometric(client, candidate, request_id=request_id)
    assert replay.status_code == 200
    assert replay.json() == result.json()
    assert len(calls) == 1
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(schema.ai_run)) == 1
