"""Automation HTTP contracts against canonical SQLite metadata, never legacy ORM."""

import hashlib
import hmac
import json
import time
from datetime import timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from db import schema_v1 as schema

SECRET = "synthetic-automation-test-secret"


def signed(body, path, timestamp=None, request_id=None):
    timestamp = str(int(time.time()) if timestamp is None else timestamp)
    request_id = request_id or str(uuid4())
    message = b".".join((timestamp.encode(), request_id.encode(), path.encode(), body))
    digest = hmac.new(SECRET.encode(), message, hashlib.sha256).hexdigest()
    return {
        "x-webhook-timestamp": timestamp,
        "x-webhook-request-id": request_id,
        "x-webhook-signature": "sha256=" + digest,
    }


@pytest.fixture
def endpoint(monkeypatch, tmp_path):
    from backend.automation import api
    from db import schema_v2, schema_v3, schema_v4, schema_v5, schema_v8, schema_v9, schema_v10
    from backend.ai.client import Completion

    class JourneyClient:
        model = "offline-journey-test"

        def __init__(self):
            self.calls = []

        def complete(self, prompt, data, retry=False):
            self.calls.append((prompt.id, data))
            if prompt.id == "P1":
                output = {
                    "roles": [
                        {
                            "role_id": role["role_id"],
                            "fit_pct": 95 - rank,
                            "why": "Matches analytical interests",
                            "strengths": ["Analysis"],
                            "watchouts": ["Practice communication"],
                        }
                        for rank, role in enumerate(data["roles"][:3])
                    ]
                }
            else:
                categories = (
                    ["knowledge"] * 3 + ["scenario"] * 2 + ["STAR"] * 2 + ["motivation"]
                )
                output = {
                    "questions": [
                        {
                            "category": category,
                            "question": f"Run {len(self.calls)} question {index}",
                            "ideal_points": ["Explain with evidence"],
                            "max_time_sec": 120,
                        }
                        for index, category in enumerate(categories)
                    ]
                }
            return Completion(json.dumps(output), self.model)

    ai_client = JourneyClient()
    monkeypatch.setattr(api, "get_ai_client", lambda: ai_client)

    monkeypatch.setenv("WEBHOOK_SECRET", SECRET)
    engine = sa.create_engine(
        f"sqlite:///{tmp_path / 'automation.db'}",
        connect_args={"check_same_thread": False},
    )

    @sa.event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    schema.metadata.create_all(engine)
    schema_v2.metadata.create_all(engine)
    schema_v3.metadata.create_all(engine)
    schema_v4.metadata.create_all(engine)
    schema_v5.metadata.create_all(engine)
    schema_v8.metadata.create_all(engine)
    schema_v9.metadata.create_all(engine)
    schema_v10.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(api, "get_session_factory", lambda: factory)
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        client.ai_client = ai_client
        client.factory = factory
        yield client, factory
    engine.dispose()


@pytest.fixture
def candidate(endpoint):
    _, factory = endpoint
    ids = {
        name: uuid4()
        for name in ("institution", "batch", "candidate", "role", "journey")
    }
    with factory.begin() as db:
        db.execute(
            schema.institution.insert().values(
                id=ids["institution"], name="Synthetic College"
            )
        )
        db.execute(
            schema.batch.insert().values(
                id=ids["batch"],
                institution_id=ids["institution"],
                name="Synthetic Batch",
            )
        )
        db.execute(
            schema.candidate.insert().values(
                id=ids["candidate"], batch_id=ids["batch"], name="Synthetic Candidate"
            )
        )
        db.execute(
            schema.role.insert().values(id=ids["role"], name="Synthetic Analyst")
        )
        for name in ("Synthetic Engineer", "Synthetic Designer"):
            db.execute(schema.role.insert().values(name=name))
        db.execute(
            schema.journey.insert().values(
                id=ids["journey"],
                candidate_id=ids["candidate"],
                target_role_id=ids["role"],
                state="REGISTERED",
            )
        )
        db.execute(schema.config_threshold.insert().values())
    return ids


@pytest.fixture
def catalogue(endpoint, candidate):
    """Canonical role-specific definitions and modules, with enforced foreign keys."""
    _, factory = endpoint
    definitions = [uuid4(), uuid4()]
    with factory.begin() as db:
        skill_id = uuid4()
        db.execute(schema.skill.insert().values(id=skill_id, name="Synthetic SQL"))
        db.execute(
            schema.role_skill.insert().values(
                role_id=candidate["role"], skill_id=skill_id
            )
        )
        for seq, definition_id in enumerate(definitions, 1):
            db.execute(
                schema.jd_assessment_def.insert().values(
                    id=definition_id,
                    role_id=candidate["role"],
                    seq=seq,
                    title=f"Synthetic JD {seq}",
                    question_bank_id=f"bank-{seq}",
                )
            )
        for track in ("A", "B"):
            for seq in (1, 2):
                db.execute(
                    schema.learning_module.insert().values(
                        title=f"Synthetic {track} {seq}",
                        role_id=candidate["role"],
                        skill_id=skill_id,
                        track=track,
                        hours=40,
                    )
                )
    return definitions


def contents(factory):
    """Capture business effects, excluding request receipts which may cache errors."""
    with factory() as db:
        return {
            table.name: sorted(
                (dict(row) for row in db.execute(sa.select(table)).mappings()),
                key=lambda row: str(row["id"]),
            )
            for table in schema.metadata.sorted_tables
        }


def post(client, workflow, payload, request_id=None):
    path = "/automation/" + workflow
    body = json.dumps(payload).encode()
    return client.post(
        path, content=body, headers=signed(body, path, request_id=request_id)
    )


@pytest.mark.parametrize(
    "kind",
    [
        "missing",
        "bad",
        "stale",
        "future",
        "path",
        "body",
        "missing-id",
        "invalid-id",
        "changed-id",
    ],
    ids=str,
)
def test_hmac_rejection_has_no_business_effects(endpoint, candidate, kind):
    client, factory = endpoint
    path = "/automation/WF-14"
    body = json.dumps(
        {"event": "error", "journey_id": str(candidate["journey"]), "data": {}}
    ).encode()
    headers = signed(body, path)
    if kind == "missing":
        headers = {}
    elif kind == "bad":
        headers["x-webhook-signature"] = "sha256=" + "0" * 64
    elif kind in {"stale", "future"}:
        offset = -601 if kind == "stale" else 601
        headers = signed(body, path, timestamp=int(time.time()) + offset)
    elif kind == "path":
        headers = signed(body, "/automation/WF-13")
    elif kind == "body":
        body += b" "
    elif kind == "missing-id":
        headers.pop("x-webhook-request-id")
    elif kind == "invalid-id":
        headers = signed(body, path, request_id="not-a-uuid")
    else:
        headers["x-webhook-request-id"] = str(uuid4())
    before = contents(factory)
    assert client.post(path, content=body, headers=headers).status_code == 401
    assert contents(factory) == before


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"{}",
        b'{"event":"test","data":[]}',
        b'{"event":"test","journey_id":"invalid","data":{}}',
    ],
    ids=["invalid-json", "missing-event", "invalid-data", "invalid-uuid"],
)
def test_invalid_envelope_has_no_business_effects(endpoint, candidate, body):
    client, factory = endpoint
    path = "/automation/WF-14"
    before = contents(factory)
    response = client.post(path, content=body, headers=signed(body, path))
    assert response.status_code == 422
    assert contents(factory) == before


def test_missing_secret_fails_closed(endpoint, candidate, monkeypatch):
    client, factory = endpoint
    monkeypatch.delenv("WEBHOOK_SECRET")
    before = contents(factory)
    response = post(client, "WF-14", {"event": "error", "journey_id": None, "data": {}})
    assert response.status_code == 503
    assert contents(factory) == before


def invoke(client, workflow, event, journey_id, data, **kwargs):
    return post(
        client,
        workflow,
        {
            "event": event,
            "journey_id": str(journey_id) if journey_id else None,
            "data": data,
        },
        **kwargs,
    )


def assigned_jd(client, candidate):
    response = invoke(
        client,
        "WF-02",
        "psychometric.submitted",
        candidate["journey"],
        {
            "traits": {"analytical": 90},
            "aptitude": {"logic": 90},
            "interests": {"technology": 90},
            "fit_score": 90,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "PSYCHOMETRIC_DONE"
    response = invoke(
        client,
        "WF-03",
        "role.selected",
        candidate["journey"],
        {"role_id": str(candidate["role"])},
    )
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "JD_ASSESSMENT"
    return response.json()["stage_attempt_id"]


def submit_scores(client, candidate, catalogue, stage_id, stage, value):
    workflow, event = (
        ("WF-04", "jd.scored") if stage == "JD" else ("WF-07", "interview.scored")
    )
    for seq in (1, 2):
        data = {"stage_attempt_id": stage_id, "seq": seq, "score": value}
        if stage == "JD":
            data["jd_def_id"] = str(catalogue[seq - 1])
        else:
            from db.schema_v4 import interview_assignment

            with client.factory() as db:
                data["scenario_id"] = db.scalar(
                    sa.select(interview_assignment.c.scenario_id).where(
                        interview_assignment.c.stage_attempt_id == UUID(stage_id),
                        interview_assignment.c.seq == seq,
                    )
                )
        response = invoke(client, workflow, event, candidate["journey"], data)
        assert response.status_code == 200, response.text
        if seq == 1:
            assert response.json()["status"] == "pending"
            assert response.json()["reason"] == "second_score_required"
            assert response.json()["state"] == (
                "JD_ASSESSMENT" if stage == "JD" else "AI_INTERVIEW"
            )
    assert response.json()["status"] == "completed"
    return response.json()


def test_onboarding_replay_and_conflicting_replay(endpoint, candidate):
    from db.schema_v3 import automation_receipt

    client, factory = endpoint
    with factory.begin() as db:
        db.execute(
            schema.journey.delete().where(schema.journey.c.id == candidate["journey"])
        )
    request_id = str(uuid4())
    data = {"candidate_id": str(candidate["candidate"])}
    response = invoke(
        client, "WF-01", "candidate.registered", None, data, request_id=request_id
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "created"
    assert response.json()["state"] == "REGISTERED"
    journey_id = UUID(response.json()["journey_id"])
    after = contents(factory)
    replay = invoke(
        client, "WF-01", "candidate.registered", None, data, request_id=request_id
    )
    assert replay.status_code == 200
    assert replay.json() == response.json()
    assert contents(factory) == after
    conflict = invoke(
        client,
        "WF-01",
        "candidate.registered",
        None,
        {"candidate_id": str(uuid4())},
        request_id=request_id,
    )
    assert conflict.status_code == 409
    assert contents(factory) == after
    duplicate = invoke(client, "WF-01", "candidate.registered", None, data)
    assert duplicate.status_code == 409
    assert contents(factory) == after
    with factory() as db:
        row = db.execute(sa.select(schema.journey)).mappings().one()
        assert row["id"] == journey_id
        assert row["candidate_id"] == candidate["candidate"]
        assert row["current_cycle"] == 1
        assert db.scalar(sa.select(sa.func.count()).select_from(schema.event_log)) == 1
        receipt = (
            db.execute(
                sa.select(automation_receipt).where(
                    automation_receipt.c.request_id == request_id
                )
            )
            .mappings()
            .one()
        )
        assert receipt["status_code"] == 200
        assert receipt["response"] == response.json()


def test_full_jd_and_interview_passing_flow(endpoint, candidate, catalogue):
    client, factory = endpoint
    jd_id = assigned_jd(client, candidate)
    result = submit_scores(client, candidate, catalogue, jd_id, "JD", 90)
    assert (
        result["decision"],
        result["avg"],
        result["threshold"],
        result["state"],
    ) == ("INTERVIEW", 90, 90, "INTERVIEW_READY")
    response = invoke(client, "WF-06", "interview.assign", candidate["journey"], {})
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "AI_INTERVIEW"
    interview_id = response.json()["stage_attempt_id"]
    result = submit_scores(client, candidate, catalogue, interview_id, "INTERVIEW", 85)
    assert (
        result["decision"],
        result["avg"],
        result["threshold"],
        result["state"],
    ) == ("ROLE_FIT", 85, 85, "ROLE_FIT")
    with factory() as db:
        attempts = (
            db.execute(
                sa.select(schema.stage_attempt).order_by(schema.stage_attempt.c.stage)
            )
            .mappings()
            .all()
        )
        assert len(attempts) == 2
        for attempt in attempts:
            assert attempt["closed_at"] is not None
            assert attempt["cycle_no"] == 1
            assert attempt["config_used"]["jd_pass"] == 90
            assert attempt["config_used"]["int_pass"] == 85
        assert {a["decision"] for a in attempts} == {"INTERVIEW", "ROLE_FIT"}
        assert (
            db.scalar(sa.select(sa.func.count()).select_from(schema.assessment_attempt))
            == 2
        )
        assert (
            db.scalar(sa.select(sa.func.count()).select_from(schema.interview_attempt))
            == 2
        )
        assert (
            db.scalar(
                sa.select(sa.func.count())
                .select_from(schema.event_log)
                .where(schema.event_log.c.event_type != "state.transitioned")
            )
            == 7
        )


@pytest.fixture(params=["A", "B"])
def learning(endpoint, candidate, catalogue, request):
    client, factory = endpoint
    track = request.param
    stage_id = assigned_jd(client, candidate)
    result = submit_scores(
        client, candidate, catalogue, stage_id, "JD", 60 if track == "A" else 90
    )
    if track == "B":
        response = invoke(client, "WF-06", "interview.assign", candidate["journey"], {})
        assert response.status_code == 200, response.text
        stage_id = response.json()["stage_attempt_id"]
        result = submit_scores(client, candidate, catalogue, stage_id, "INTERVIEW", 60)
    assert result["decision"] == "LEARNING_" + track
    workflow = "WF-05" if track == "A" else "WF-08"
    response = invoke(
        client,
        workflow,
        "learning.assign",
        candidate["journey"],
        {"stage_attempt_id": stage_id},
    )
    assert response.status_code == 200, response.text
    plan_id = response.json()["plan_id"]
    assert response.json()["target_hours"] == result["hours"]
    with factory() as db:
        items = (
            db.execute(
                sa.select(schema.learning_plan_item).where(
                    schema.learning_plan_item.c.plan_id == UUID(plan_id)
                )
            )
            .mappings()
            .all()
        )
        assert len(items) == 2
        assert sum(item["hours"] for item in items) == Decimal(str(result["hours"]))
    return {
        "track": track,
        "stage_id": stage_id,
        "plan_id": plan_id,
        "items": [str(item["id"]) for item in items],
        "workflow": workflow,
    }


def test_learning_completion_and_retry(endpoint, candidate, learning):
    client, factory = endpoint
    journey_id = candidate["journey"]
    plan_data = {"plan_id": learning["plan_id"]}
    # Assignment with a fresh request ID reuses the canonical plan and its items.
    before = contents(factory)
    response = invoke(client, learning["workflow"], "learning.assign", journey_id, {})
    assert response.status_code == 200
    assert response.json()["plan_id"] == learning["plan_id"]
    after = contents(factory)
    assert after["learning_plan"] == before["learning_plan"]
    assert after["learning_plan_item"] == before["learning_plan_item"]
    before = after
    response = invoke(client, "WF-09", "retry.requested", journey_id, plan_data)
    assert response.status_code == 409
    assert contents(factory) == before

    def complete(pct, quiz):
        return invoke(
            client,
            "WF-09",
            "learning.completed",
            journey_id,
            {
                **plan_data,
                "quiz_passed": quiz,
                "progress": [
                    {"item_id": item, "progress_pct": pct} for item in learning["items"]
                ],
            },
        )

    response = complete(79, True)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "blocked"
    assert "below required" in response.json()["reason"]
    response = complete(80, False)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "blocked"
    assert response.json()["reason"] == "Mini-quiz not passed"
    response = complete(80, True)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "completed"
    with factory() as db:
        plan = (
            db.execute(
                sa.select(schema.learning_plan).where(
                    schema.learning_plan.c.id == UUID(learning["plan_id"])
                )
            )
            .mappings()
            .one()
        )
        assert plan["status"] == "COMPLETED"
        assert plan["quiz_passed"] is True
        assert plan["completed_at"] is not None
    response = invoke(client, "WF-09", "retry.requested", journey_id, plan_data)
    assert response.status_code == 200
    assert response.json()["status"] == "blocked"
    assert "Cool-off period" in response.json()["reason"]
    # Age the canonical failed attempt rather than sleeping or bypassing the rule.
    with factory.begin() as db:
        db.execute(
            schema.stage_attempt.update()
            .where(schema.stage_attempt.c.id == UUID(learning["stage_id"]))
            .values(closed_at=schema.now() - timedelta(days=8))
        )
    response = invoke(client, "WF-09", "retry.requested", journey_id, plan_data)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "assigned"
    assert result["cycle"] == 2
    assert result["state"] == (
        "JD_ASSESSMENT" if learning["track"] == "A" else "AI_INTERVIEW"
    )
    assert result["stage_attempt_id"] != learning["stage_id"]
    if learning["track"] == "B":
        from db.schema_v4 import interview_assignment

        with factory() as db:
            old_scripts = (
                db.execute(
                    sa.select(interview_assignment.c.script).where(
                        interview_assignment.c.stage_attempt_id
                        == UUID(learning["stage_id"])
                    )
                )
                .scalars()
                .all()
            )
        old_questions = {
            q["question"] for script in old_scripts for q in script["questions"]
        }
        new_questions = {
            q["question"]
            for item in result["interviews"]
            for q in item["script"]["questions"]
        }
        assert len(new_questions) == 16
        assert old_questions.isdisjoint(new_questions)
        last_inputs = [
            data for prompt, data in client.ai_client.calls if prompt == "P3"
        ][-2:]
        assert all(
            old_questions.issubset(set(data["previous_questions"]))
            for data in last_inputs
        )
    with factory() as db:
        attempt = (
            db.execute(
                sa.select(schema.stage_attempt).where(
                    schema.stage_attempt.c.id == UUID(result["stage_attempt_id"])
                )
            )
            .mappings()
            .one()
        )
        assert attempt["cycle_no"] == 2
        assert attempt["closed_at"] is None
        assert attempt["stage"] == ("JD" if learning["track"] == "A" else "INTERVIEW")
        assert (
            db.scalar(
                sa.select(schema.journey.c.current_cycle).where(
                    schema.journey.c.id == journey_id
                )
            )
            == 2
        )
    before = contents(factory)
    response = invoke(client, "WF-09", "retry.requested", journey_id, plan_data)
    assert response.status_code == 409
    assert contents(factory) == before


@pytest.mark.parametrize(
    "workflow,event,journey,data,status",
    [
        ("WF-99", "workflow.failed", "existing", {}, 404),
        ("WF-02", "role.selected", "existing", {}, 422),
        ("WF-02", "psychometric.submitted", None, {}, 422),
        ("WF-02", "psychometric.submitted", "missing", {}, 404),
        ("WF-02", "psychometric.submitted", "existing", {}, 422),
        ("WF-01", "candidate.registered", None, {"candidate_id": "invalid"}, 422),
        ("WF-01", "candidate.registered", None, {"candidate_id": str(uuid4())}, 404),
        ("WF-03", "role.selected", "existing", {"role_id": str(uuid4())}, 409),
    ],
    ids=[
        "unknown-workflow",
        "wrong-event",
        "missing-journey",
        "unknown-journey",
        "missing-fields",
        "invalid-candidate-id",
        "unknown-candidate",
        "wrong-state",
    ],
)
def test_invalid_event_and_data_are_atomic(
    endpoint, candidate, workflow, event, journey, data, status
):
    client, factory = endpoint
    journey_id = (
        candidate["journey"] if journey == "existing" else uuid4() if journey else None
    )
    before = contents(factory)
    request_id = str(uuid4())
    response = invoke(client, workflow, event, journey_id, data, request_id=request_id)
    assert response.status_code == status, response.text
    assert contents(factory) == before
    replay = invoke(client, workflow, event, journey_id, data, request_id=request_id)
    assert replay.status_code == status
    assert replay.json() == response.json()
    assert contents(factory) == before


@pytest.mark.parametrize(
    "field,value",
    [
        ("traits", {}),
        ("aptitude", []),
        ("interests", {"technology": True}),
        ("fit_score", -1),
        ("fit_score", 101),
        ("fit_score", "90"),
        ("fit_score", 90.1234),
        ("unexpected", "field"),
    ],
)
def test_invalid_psychometric_data_rolls_back(endpoint, candidate, field, value):
    client, factory = endpoint
    data = {
        "traits": {"analytical": 90},
        "aptitude": {"logic": 90},
        "interests": {"technology": 90},
        "fit_score": 90,
    }
    data[field] = value
    before = contents(factory)
    response = invoke(
        client, "WF-02", "psychometric.submitted", candidate["journey"], data
    )
    assert response.status_code == 422, response.text
    assert contents(factory) == before


@pytest.mark.parametrize(
    "field,value,status",
    [
        ("seq", True, 422),
        ("seq", 3, 422),
        ("score", True, 422),
        ("score", -1, 422),
        ("score", 101, 422),
        ("score", "90", 422),
        ("stage_attempt_id", "invalid", 422),
        ("stage_attempt_id", str(uuid4()), 404),
    ],
)
def test_invalid_jd_scores_have_no_effects(
    endpoint, candidate, catalogue, field, value, status
):
    client, factory = endpoint
    stage_id = assigned_jd(client, candidate)
    data = {
        "stage_attempt_id": stage_id,
        "seq": 1,
        "score": 90,
        "jd_def_id": str(catalogue[0]),
    }
    data[field] = value
    before = contents(factory)
    response = invoke(client, "WF-04", "jd.scored", candidate["journey"], data)
    assert response.status_code == status, response.text
    assert contents(factory) == before


@pytest.mark.parametrize(
    "kind", ["duplicate", "foreign-item", "decrease", "invalid-quiz"]
)
def test_invalid_learning_progress_rolls_back(endpoint, candidate, learning, kind):
    client, factory = endpoint
    item_id = learning["items"][0]
    base = {
        "plan_id": learning["plan_id"],
        "quiz_passed": True,
        "progress": [{"item_id": item_id, "progress_pct": 50}],
    }
    response = invoke(client, "WF-09", "learning.completed", candidate["journey"], base)
    assert response.status_code == 200, response.text
    data = {**base, "progress": [{"item_id": item_id, "progress_pct": 100}]}
    if kind == "duplicate":
        data["progress"].append({"item_id": item_id, "progress_pct": 100})
    elif kind == "foreign-item":
        data["progress"].append({"item_id": str(uuid4()), "progress_pct": 100})
    elif kind == "decrease":
        data["progress"].append({"item_id": learning["items"][1], "progress_pct": 100})
        data["progress"].append({"item_id": item_id, "progress_pct": 49})
        data["progress"] = data["progress"][1:]
    else:
        data["quiz_passed"] = 1
    before = contents(factory)
    response = invoke(client, "WF-09", "learning.completed", candidate["journey"], data)
    assert response.status_code == 422, response.text
    assert contents(factory) == before
