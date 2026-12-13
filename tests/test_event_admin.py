"""Admin recovery uses committed evidence only, never workflow execution."""
import hashlib
import json
from datetime import datetime
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from backend.events import admin, worker
from db import schema_v1, schema_v2, schema_v3, schema_v7

AUTH = {"Authorization": "Bearer synthetic-admin-token"}
BASE = "/admin/journey/events"


@pytest.fixture
def endpoint(tmp_path, monkeypatch):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'admin.db'}",
                              connect_args={"check_same_thread": False})
    for schema in (schema_v1, schema_v2, schema_v3, schema_v7):
        schema.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setenv("ADMIN_API_TOKEN", "synthetic-admin-token")
    monkeypatch.setattr(admin, "get_session_factory", lambda: factory)

    def forbidden(*args, **kwargs):
        pytest.fail("Admin recovery must not execute a workflow")

    monkeypatch.setattr(worker, "execute_integrated", forbidden)
    app = FastAPI()
    app.include_router(admin.router)
    with TestClient(app) as client:
        yield client, factory
    engine.dispose()


def event(factory, status="reconciliation", **changes):
    event_id = str(uuid4())
    payload = json.dumps({"sensitive": "candidate input"})
    values = dict(id=event_id, payload=payload,
                  payload_hash=hashlib.sha256(payload.encode()).hexdigest(), status=status)
    values.update(changes)
    with factory.begin() as db:
        db.execute(schema_v7.event_inbox.insert().values(**values))
    return event_id, values["payload_hash"]


def receipt(factory, event_id, digest, source="canonical", code=200, outcome=None):
    table = schema_v3.automation_receipt if source == "canonical" else schema_v2.ai_request
    key = event_id if source == "canonical" else str(uuid5(
        NAMESPACE_URL, f"automation-request:{event_id}"))
    with factory.begin() as db:
        db.execute(table.insert().values(request_id=key, request_hash=digest,
                   status_code=code, response=outcome if outcome is not None else {"ok": True}))


def reconcile(client, event_id, **kwargs):
    return client.post(f"{BASE}/{event_id}/reconcile", headers=AUTH,
                       json=kwargs or {"incident_reference": "INC-synthetic-1"})


def stored(factory, table):
    with factory() as db:
        return [dict(row) for row in db.execute(sa.select(table)).mappings()]


def test_authentication_is_separate_and_fail_closed(endpoint, monkeypatch):
    client, factory = endpoint
    event_id, _ = event(factory)
    for headers in ({}, {"Authorization": "Bearer publisher-token"}):
        assert client.get(BASE, headers=headers).status_code == 401
        assert client.post(f"{BASE}/{event_id}/reconcile", headers=headers,
                           json={"incident_reference": "INC-1"}).status_code == 401
    monkeypatch.delenv("ADMIN_API_TOKEN")
    assert client.get(BASE, headers=AUTH).status_code == 503
    assert reconcile(client, event_id).status_code == 503
    assert stored(factory, schema_v1.event_log) == []


def test_filtered_bounded_queue_omits_sensitive_data(endpoint):
    client, factory = endpoint
    ids = sorted(event(factory)[0] for _ in range(3))
    event(factory, "succeeded", outcome={"secret": "result"})
    # Set equal timestamps to verify deterministic ID tie-breaking.
    with factory.begin() as db:
        db.execute(schema_v7.event_inbox.update().values(
            created_at=datetime(2026, 1, 1)))
    result = client.get(BASE, headers=AUTH, params={"status": "reconciliation", "limit": 1, "offset": 1})
    assert result.status_code == 200
    assert result.headers["cache-control"] == "no-store"
    assert [item["id"] for item in result.json()["items"]] == ids[1:2]
    for item in client.get(BASE, headers=AUTH).json()["items"]:
        assert not {"payload", "payload_hash", "outcome"} & item.keys()
    for params in ({"status": "unknown"}, {"limit": 0}, {"limit": 101}, {"offset": -1}, {"offset": 10001}):
        assert client.get(BASE, headers=AUTH, params=params).status_code == 422


@pytest.mark.parametrize("source,code,status", [
    ("canonical", 200, "succeeded"), ("outer", 502, "failed"),
    ("canonical", 422, "failed"), ("outer", 201, "succeeded")])
def test_receipt_recovery_is_atomic_audited_and_not_replayed(endpoint, source, code, status):
    client, factory = endpoint
    event_id, digest = event(factory, "processing")
    receipt(factory, event_id, digest, source, code)
    before = stored(factory, schema_v7.event_inbox)[0]
    result = reconcile(client, event_id)
    assert result.status_code == 200
    assert result.headers["cache-control"] == "no-store"
    assert result.json()["status"] == status
    after = stored(factory, schema_v7.event_inbox)[0]
    assert after["payload"] == before["payload"] and after["payload_hash"] == digest
    assert after["status_code"] == code and after["outcome"] == {"ok": True}
    assert after["finished_at"] is not None
    audit, = stored(factory, schema_v1.event_log)
    assert audit["actor"] == "admin-api" and audit["event_type"] == "event.reconciled"
    assert audit["payload"]["incident_reference"] == "INC-synthetic-1"
    assert audit["payload"]["previous_status"] == "processing"
    assert reconcile(client, event_id).status_code == 409
    assert len(stored(factory, schema_v1.event_log)) == 1
    assert not worker.run_once(factory)


@pytest.mark.parametrize("case", ["missing", "unfinished", "hash", "payload", "disagree", "code"])
def test_missing_or_conflicting_evidence_keeps_event_blocked(endpoint, case):
    client, factory = endpoint
    event_id, digest = event(factory)
    if case == "unfinished":
        receipt(factory, event_id, digest, code=None)
    elif case == "hash":
        receipt(factory, event_id, "different-hash")
    elif case == "payload":
        receipt(factory, event_id, digest)
        with factory.begin() as db:
            db.execute(schema_v7.event_inbox.update().values(payload="tampered"))
    elif case == "disagree":
        receipt(factory, event_id, digest)
        receipt(factory, event_id, digest, source="outer", code=502)
    elif case == "code":
        receipt(factory, event_id, digest, code=199)
    before = stored(factory, schema_v7.event_inbox)
    assert reconcile(client, event_id).status_code == 409
    assert stored(factory, schema_v7.event_inbox) == before
    assert stored(factory, schema_v1.event_log) == []


@pytest.mark.parametrize("status", ["pending", "succeeded", "failed"])
def test_only_unresolved_states_are_eligible(endpoint, status):
    client, factory = endpoint
    event_id, digest = event(factory, status)
    receipt(factory, event_id, digest)
    before = stored(factory, schema_v7.event_inbox)
    assert reconcile(client, event_id).status_code == 409
    assert stored(factory, schema_v7.event_inbox) == before
    assert stored(factory, schema_v1.event_log) == []


def test_matching_receipts_and_unfinished_outer_claim(endpoint):
    client, factory = endpoint
    for outer_code in (200, None):
        event_id, digest = event(factory)
        receipt(factory, event_id, digest)
        receipt(factory, event_id, digest, source="outer", code=outer_code)
        assert reconcile(client, event_id).json()["status"] == "succeeded"
    assert len(stored(factory, schema_v1.event_log)) == 2


@pytest.mark.parametrize("body", [b"{}", b"[]", b"invalid", b'{"incident_reference":" "}',
    b'{"incident_reference":12}', b'{"incident_reference":"INC","status":"succeeded"}',
    json.dumps({"incident_reference": "x" * 201}).encode()])
def test_invalid_resolution_cannot_invent_an_outcome(endpoint, body):
    client, factory = endpoint
    event_id, digest = event(factory)
    receipt(factory, event_id, digest)
    result = client.post(f"{BASE}/{event_id}/reconcile", headers=AUTH, content=body)
    assert result.status_code == 422
    assert stored(factory, schema_v7.event_inbox)[0]["status"] == "reconciliation"
    assert stored(factory, schema_v1.event_log) == []


def test_request_boundaries(endpoint):
    client, factory = endpoint
    event_id, _ = event(factory)
    assert client.post(f"{BASE}/{event_id}/reconcile", headers=AUTH,
                       content=b" " * 4097).status_code == 413
    assert reconcile(client, "not-a-uuid").status_code == 422
    assert reconcile(client, str(uuid4())).status_code == 404
    assert stored(factory, schema_v1.event_log) == []


def test_audit_failure_rolls_back_resolution(endpoint):
    client, factory = endpoint
    event_id, digest = event(factory)
    receipt(factory, event_id, digest)
    before = stored(factory, schema_v7.event_inbox)
    # Simulate unavailable audit storage after the conditional status update.
    schema_v1.event_log.drop(factory.kw["bind"])
    assert reconcile(client, event_id).status_code == 503
    assert stored(factory, schema_v7.event_inbox) == before
