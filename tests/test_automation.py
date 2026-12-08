"""Automation HTTP contracts against canonical SQLite metadata, never legacy ORM."""
import hashlib
import hmac
import json
import time
from uuid import uuid4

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
    return {"x-webhook-timestamp": timestamp, "x-webhook-request-id": request_id,
            "x-webhook-signature": "sha256=" + digest}


@pytest.fixture
def endpoint(monkeypatch, tmp_path):
    from backend.automation import api
    from db import schema_v3  # Register receipt tables on canonical metadata.

    monkeypatch.setenv("WEBHOOK_SECRET", SECRET)
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'automation.db'}",
                              connect_args={"check_same_thread": False})

    @sa.event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    schema.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(api, "get_session_factory", lambda: factory)
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        yield client, factory
    engine.dispose()


@pytest.fixture
def candidate(endpoint):
    _, factory = endpoint
    ids = {name: uuid4() for name in ("institution", "batch", "candidate", "role", "journey")}
    with factory.begin() as db:
        db.execute(schema.institution.insert().values(id=ids["institution"], name="Synthetic College"))
        db.execute(schema.batch.insert().values(id=ids["batch"], institution_id=ids["institution"],
                                               name="Synthetic Batch"))
        db.execute(schema.candidate.insert().values(id=ids["candidate"], batch_id=ids["batch"],
                                                   name="Synthetic Candidate"))
        db.execute(schema.role.insert().values(id=ids["role"], name="Synthetic Analyst"))
        db.execute(schema.journey.insert().values(id=ids["journey"], candidate_id=ids["candidate"],
                                                 target_role_id=ids["role"], state="REGISTERED"))
        db.execute(schema.config_threshold.insert().values())
    return ids


def contents(factory):
    """Capture business effects, excluding request receipts which may cache errors."""
    with factory() as db:
        return {table.name: sorted((dict(row) for row in db.execute(sa.select(table)).mappings()),
                                   key=lambda row: str(row["id"]))
                for table in schema.metadata.sorted_tables
                if table.name in {"journey", "stage_attempt", "assessment_attempt", "interview_attempt",
                                  "event_log", "learning_plan", "readiness_snapshot", "mentor_flag"}}


def post(client, workflow, payload, request_id=None):
    path = "/automation/" + workflow
    body = json.dumps(payload).encode()
    return client.post(path, content=body, headers=signed(body, path, request_id=request_id))


@pytest.mark.parametrize("kind", ["missing", "bad", "stale", "future", "path", "body",
                                  "missing-id", "invalid-id", "changed-id"], ids=str)
def test_hmac_rejection_has_no_business_effects(endpoint, candidate, kind):
    client, factory = endpoint
    path = "/automation/WF-14"
    body = json.dumps({"event": "error", "journey_id": str(candidate["journey"]), "data": {}}).encode()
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


@pytest.mark.parametrize("body", [b"not json", b"{}", b'{"event":"test","data":[]}',
                                 b'{"event":"test","journey_id":"invalid","data":{}}'],
                         ids=["invalid-json", "missing-event", "invalid-data", "invalid-uuid"])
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
