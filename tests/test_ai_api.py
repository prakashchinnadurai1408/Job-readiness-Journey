"""Signed AI endpoint tests: no provider, PostgreSQL, or n8n required."""
import hashlib
import hmac
import json
import time

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.ai import api
from backend.ai.client import MockClient
from db.schema_v1 import ai_run

SECRET = "test-only-webhook-secret"
OUTPUT = {"summary": "Practice SQL.", "actions": ["Read", "Practice", "Review"], "eta_days": 7}
PAYLOAD = {"input": {"readiness": 60, "skill_gaps": {"SQL": 30}, "context": "Learning"}}


def signed(body, path="/ai/P5", timestamp=None):
    timestamp = str(int(time.time()) if timestamp is None else timestamp)
    message = timestamp.encode() + b"." + path.encode() + b"." + body
    digest = hmac.new(SECRET.encode(), message, hashlib.sha256).hexdigest()
    return {"x-webhook-timestamp": timestamp, "x-webhook-signature": "sha256=" + digest}


@pytest.fixture
def endpoint(monkeypatch):
    monkeypatch.setenv("WEBHOOK_SECRET", SECRET)
    engine = sa.create_engine("sqlite://", connect_args={"check_same_thread": False},
                              poolclass=StaticPool)
    ai_run.create(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(api, "get_session_factory", lambda: factory)
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[api.get_ai_client] = lambda: MockClient([OUTPUT])
    with TestClient(app) as client:
        yield client, app, factory
    engine.dispose()


def test_signed_success(endpoint):
    client, _, factory = endpoint
    body = json.dumps(PAYLOAD).encode()
    response = client.post("/ai/P5", content=body, headers=signed(body))
    assert response.status_code == 200
    assert response.json()["output"] == OUTPUT
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(ai_run)) == 1


@pytest.mark.parametrize("kind", ["missing", "expired", "tampered", "path", "unicode"])
def test_invalid_signatures_never_call_provider(endpoint, kind):
    client, app, factory = endpoint
    app.dependency_overrides[api.get_ai_client] = lambda: MockClient([])
    body = json.dumps(PAYLOAD).encode()
    headers = signed(body)
    if kind == "missing":
        headers = {}
    elif kind == "expired":
        headers = signed(body, timestamp=int(time.time()) - 301)
    elif kind == "tampered":
        body += b" "
    elif kind == "path":
        headers = signed(body, path="/ai/P4")
    else:
        headers["x-webhook-signature"] = "invalid"
    response = client.post("/ai/P5", content=body, headers=headers)
    assert response.status_code == 401
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(ai_run)) == 0


@pytest.mark.parametrize("body,status", [(b"not json", 422), (b"{}", 422),
                                            (b"x" * (api.MAX_BODY + 1), 413)],
                         ids=["invalid-json", "missing-input", "oversized"])
def test_bad_envelope_or_oversized_body(endpoint, body, status):
    response = endpoint[0].post("/ai/P5", content=body, headers=signed(body))
    assert response.status_code == status


def test_invalid_input_and_unknown_prompt(endpoint):
    client = endpoint[0]
    body = b'{"input":{"candidate_email":"not allowed"}}'
    assert client.post("/ai/P5", content=body, headers=signed(body)).status_code == 422
    body = json.dumps(PAYLOAD).encode()
    assert client.post("/ai/unknown", content=body,
                       headers=signed(body, "/ai/unknown")).status_code == 404


def test_failure_audits_survive_http_error(endpoint):
    client, app, factory = endpoint
    app.dependency_overrides[api.get_ai_client] = lambda: MockClient(["bad", "bad"])
    body = json.dumps(PAYLOAD).encode()
    response = client.post("/ai/P5", content=body, headers=signed(body))
    assert response.status_code == 502
    assert response.json()["detail"]["route"] == "WF-14"
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(ai_run)) == 2


def test_disabled_and_missing_auth_configuration(endpoint, monkeypatch):
    client, app, _ = endpoint
    app.dependency_overrides.clear()
    monkeypatch.setenv("AI_MODE", "disabled")
    body = json.dumps(PAYLOAD).encode()
    assert client.post("/ai/P5", content=body, headers=signed(body)).status_code == 503
    monkeypatch.delenv("WEBHOOK_SECRET")
    assert client.post("/ai/P5", content=body, headers=signed(body)).status_code == 503
