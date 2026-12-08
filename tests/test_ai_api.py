"""Signed AI endpoint tests: no provider, PostgreSQL, or n8n required."""
import hashlib
import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from backend.ai import api
from backend.ai.client import MockClient
from db.schema_v1 import ai_run
from db.schema_v2 import ai_request

SECRET = "test-only-webhook-secret"
OUTPUT = {"summary": "Practice SQL.", "actions": ["Read", "Practice", "Review"], "eta_days": 7}
PAYLOAD = {"input": {"readiness": 60, "skill_gaps": {"SQL": 30}, "context": "Learning"}}


def signed(body, path="/ai/P5", timestamp=None, request_id=None):
    timestamp = str(int(time.time()) if timestamp is None else timestamp)
    request_id = request_id or str(uuid4())
    message = (timestamp.encode() + b"." + request_id.encode() + b"."
               + path.encode() + b"." + body)
    digest = hmac.new(SECRET.encode(), message, hashlib.sha256).hexdigest()
    return {"x-webhook-timestamp": timestamp, "x-webhook-signature": "sha256=" + digest,
            "x-webhook-request-id": request_id}


@pytest.fixture
def endpoint(monkeypatch, tmp_path):
    monkeypatch.setenv("WEBHOOK_SECRET", SECRET)
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'ai.db'}",
                              connect_args={"check_same_thread": False})
    ai_run.create(engine)
    ai_request.create(engine)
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


@pytest.mark.parametrize("kind", ["missing", "expired", "tampered", "path", "unicode",
                                  "missing-id", "invalid-id", "changed-id"])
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
    elif kind == "missing-id":
        headers.pop("x-webhook-request-id")
    elif kind == "invalid-id":
        headers = signed(body, request_id="not-a-uuid")
    elif kind == "changed-id":
        headers["x-webhook-request-id"] = str(uuid4())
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


@pytest.mark.parametrize("failure", [False, True], ids=["success", "failure"])
def test_sequential_replay_returns_stored_result(endpoint, failure):
    client, app, factory = endpoint
    provider = MockClient(["bad", "bad"] if failure else [OUTPUT])
    app.dependency_overrides[api.get_ai_client] = lambda: provider
    body = json.dumps(PAYLOAD).encode()
    headers = signed(body)
    first = client.post("/ai/P5", content=body, headers=headers)
    replay = client.post("/ai/P5", content=body, headers=headers)
    refreshed = signed(body, timestamp=int(time.time()) + 1,
                       request_id=headers["x-webhook-request-id"])
    later = client.post("/ai/P5", content=body, headers=refreshed)
    assert first.status_code == (502 if failure else 200)
    assert replay.status_code == later.status_code == first.status_code
    assert replay.json() == later.json() == first.json()
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(ai_request)) == 1
        assert db.scalar(sa.select(sa.func.count()).select_from(ai_run)) == (2 if failure else 1)


def test_request_id_cannot_be_reused_for_other_content(endpoint):
    client = endpoint[0]
    body = json.dumps(PAYLOAD).encode()
    headers = signed(body)
    assert client.post("/ai/P5", content=body, headers=headers).status_code == 200
    changed = body + b" "
    response = client.post("/ai/P5", content=changed,
                           headers=signed(changed, request_id=headers["x-webhook-request-id"]))
    assert response.status_code == 409


def test_concurrent_replay_claims_only_one_execution(endpoint):
    client, app, factory = endpoint
    started, release = Event(), Event()

    class BlockingClient(MockClient):
        calls = 0

        def complete(self, *args, **kwargs):
            self.calls += 1
            started.set()
            assert release.wait(10), "test did not release provider"
            return super().complete(*args, **kwargs)

    provider = BlockingClient([OUTPUT])
    app.dependency_overrides[api.get_ai_client] = lambda: provider
    body = json.dumps(PAYLOAD).encode()
    headers = signed(body)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(client.post, "/ai/P5", content=body, headers=headers)
        try:
            assert started.wait(10), "provider did not start"
            duplicate = pool.submit(client.post, "/ai/P5", content=body, headers=headers).result(10)
            assert duplicate.status_code == 409
            assert duplicate.headers["retry-after"] == "2"
        finally:
            release.set()
        result = first.result(10)
    replay = client.post("/ai/P5", content=body, headers=headers)
    assert result.status_code == replay.status_code == 200
    assert result.json() == replay.json()
    assert provider.calls == 1
    with factory() as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(ai_run)) == 1
